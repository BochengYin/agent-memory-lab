"""Spending follows physical executions, including failures, without zero filling."""

from copy import deepcopy
import json

from tests.unit.test_rsi_memory_report import assignment, completed, gateway, seal, telemetry, write
from tools.rsi_memory_study import research_cost


def phase(index=1, *, role="source_solver", model="observed", effort="low", requests=3,
          input_tokens=100, output_tokens=10, wall=7, stage="diagnostic"):
    return {"run_id": "report-assignment", "phase_index": index, "stage": stage,
        "role": role, "result": "CandidateCompleted", "elapsed_seconds": wall,
        "model_usage_applicable": stage in {"diagnostic", "capture"},
        "model": model, "observed_effort": effort,
        "usage": {"model_request_count": requests, "inference_request_count": requests,
                  "input_tokens": input_tokens, "output_tokens": output_tokens,
                  "cost_usd": 900}}


def run(identity="physical-source", *, assignment_id="source-a", role="source", phases=None,
        status="completed", campaign_status="finished", sha="a" * 64):
    return {"assignment_id": assignment_id, "campaign": "campaign", "kind": "coding",
        "role": role, "status": status, "campaign_status": campaign_status,
        "runtime_run_id": identity, "run_elapsed_seconds": 20,
        "telemetry": {"path": assignment_id + "/telemetry.json", "sha256": sha},
        "identity_artifact": {"path": assignment_id + "/cells.json", "sha256": "b" * 64},
        "phase_usage": [phase()] if phases is None else phases}


def test_shared_source_and_capture_count_once_and_rejected_writer_still_costs():
    source = run(phases=[phase(), phase(2, role="source_writer_capture", model="teacher",
        effort="medium", requests=2, input_tokens=60, output_tokens=6, wall=4, stage="capture")])
    duplicate = deepcopy(source)
    duplicate["assignment_id"] = "same-source-referenced-again"
    for item in duplicate["phase_usage"]:
        item["run_id"] = duplicate["assignment_id"]
    rejected = run("physical-writer", assignment_id="scoped", role="independent_writer",
        phases=[phase(role="independent_writer_solver", requests=5)])
    rejected.update(kind="independent_writer", format_status="fail")
    report = research_cost.aggregate_assignments([source, duplicate, rejected], [])
    assert report["assigned_records"] == 3 and report["unique_terminal_runtime_runs"] == 2
    assert report["duplicate_assignment_aliases"] == 1
    assert report["terminal_phase_subtotal"]["usage"]["model_request_count"]["total"] == 10
    assert report["terminal_phase_subtotal"]["phase_wall_seconds"]["total"] == 18
    groups = {row["role"]: row for row in report["by_actual_model_effort_role"]}
    assert groups["source_writer_capture"]["actual_model"] == "teacher"
    assert groups["source_writer_capture"]["actual_effort"] == "medium"
    assert groups["source_writer_capture"]["unique_run_count"] == 1
    assert report["runs"][1]["format_status"] == "fail"
    assert "cost_usd" not in json.dumps(report)


def test_timeout_usage_is_unknown_infra_usage_included_pending_and_unstarted_not_zero():
    timeout = run("timed-out", status="timeout", phases=[phase(requests=None,
        input_tokens=None, output_tokens=None, wall=60, model="unknown", effort=None)])
    infra = run("infra", assignment_id="infra", status="infrastructure_failed")
    infra["raw_validity"] = "infra_invalid"
    pending = run("pending", assignment_id="pending", status="running", campaign_status="running")
    missing = run(None, assignment_id="not-started", status="not_started", phases=[])
    report = research_cost.aggregate_assignments([timeout, infra, pending, missing], [])
    assert report["unique_terminal_runtime_runs"] == 2
    assert report["excluded_assignment_count"] == 2
    usage = report["terminal_phase_subtotal"]["usage"]["model_request_count"]
    assert usage == {"known_sum": 3, "known_count": 1, "missing_count": 1,
                     "total": None, "unit_count": 2, "coverage": .5}
    assert report["terminal_phase_subtotal"]["phase_wall_seconds"]["total"] == 67
    assert report["all_assigned_usage_complete"] is False
    assert report["all_assigned_usage_total"]["input_tokens"] is None
    assert all(row["realized_usage"] is None for row in report["excluded_assignments"])


def test_conflicting_physical_identity_becomes_unknown_not_best_or_doubled_evidence():
    first = run()
    second = run(assignment_id="conflict", sha="c" * 64)
    report = research_cost.aggregate_assignments([first, second], [])
    assert report["unique_terminal_runtime_runs"] == 1
    assert report["terminal_evidence_status_counts"] == {"conflicting": 1}
    assert report["terminal_phase_subtotal"]["usage"]["model_request_count"]["total"] is None
    assert report["issues"] == [{"code": "physical_run_evidence_conflict", "runtime_run_id": "physical-source"}]
    assert report["runs"][0]["run_elapsed_seconds"] is None


def test_distinct_executions_of_alias_task_are_not_deduplicated_and_missing_phases_unknown():
    first, second = run("physical-one"), run("physical-two", assignment_id="alias")
    first["task_id"] = "public-issue-a"
    second["task_id"] = "public-issue-b"
    missing = run("lost-telemetry", assignment_id="lost", phases=[])
    missing["telemetry"] = None
    identity_unknown = run(None, assignment_id="missing-identity")
    report = research_cost.aggregate_assignments([first, second, missing, identity_unknown], [])
    assert report["unique_terminal_runtime_runs"] == 3
    assert report["duplicate_assignment_aliases"] == 0
    usage = report["terminal_phase_subtotal"]["usage"]["input_tokens"]
    assert usage["known_sum"] == 200 and usage["missing_count"] == 1 and usage["total"] is None
    assert report["excluded_assignments"][0]["exclusion_reason"] == "physical_run_identity_unknown"


def test_cli_reads_harness_evidence_only_and_separates_cpu_wall_from_model_usage(tmp_path, monkeypatch):
    row = assignment("reader")
    directory = seal(tmp_path, [row])
    write(directory / "cells.json", [completed(row, run_id="actual-runtime")])
    write(directory / "terminal.json", {"status": "finished", "elapsed_seconds": 25})
    telemetry(directory, row, phases=[
        {"stage": "diagnostic", "elapsed_seconds": 10, "gateway_runtime": gateway()},
        {"stage": "evaluation", "elapsed_seconds": 3},
        {"stage": "close", "elapsed_seconds": 2}])
    # An evidence importer must never traverse a workspace/private subtree.
    private = directory / "stage2-test/work/reader/private-candidate-snapshots/secret.json"
    private.parent.mkdir(parents=True)
    private.write_text("secret")
    read_text = type(private).read_text
    read_bytes = type(private).read_bytes

    def check(path):
        if path.is_relative_to(tmp_path):
            assert not any(part.startswith("private") for part in path.relative_to(tmp_path).parts)

    def text(path, *args, **kwargs):
        check(path)
        return read_text(path, *args, **kwargs)

    def binary(path, *args, **kwargs):
        check(path)
        return read_bytes(path, *args, **kwargs)

    monkeypatch.setattr(type(private), "read_text", text)
    monkeypatch.setattr(type(private), "read_bytes", binary)
    output = tmp_path / "reports/research-cost"
    assert research_cost.main(["--root", str(tmp_path), "--output", str(output)]) == 0
    report = json.loads((output / "research-usage.json").read_bytes())
    assert report["unique_terminal_runtime_runs"] == 1
    assert report["runs"][0]["runtime_run_id"] == "actual-runtime"
    assert report["terminal_phase_subtotal"]["phase_wall_seconds"]["total"] == 15
    assert report["campaign_wall_seconds"]["total"] == 25
    assert report["terminal_phase_subtotal"]["usage"]["model_request_count"]["total"] == 2
    cpu = [item for item in report["by_actual_model_effort_role"] if item["actual_model"] == "not_applicable"]
    assert len(cpu) == 2 and all(item["usage"]["input_tokens"]["unit_count"] == 0 for item in cpu)
    assert "不计算美元" in (output / "research-usage.zh.md").read_text()
    assert "cost_usd" not in json.dumps(report)
