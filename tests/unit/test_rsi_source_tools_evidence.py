"""Source tool export is opt-in, pinned, observational and writer-compatible."""

import json
from copy import deepcopy

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_writer import source_evidence_bytes
from agent_memory_lab.models.agent import (
    AgentPhaseRequest, AgentProcessResult, StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy
from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter
from tests.unit.test_rsi_source_evidence import source, authored_context, _write
from tests.unit.test_rsi_source_trace import Delegate, Transport, _event, _stdout
from tools.rsi_memory_study import source_tools_evidence as exporter
from tools.rsi_memory_study.source_trace import SourceTraceWrapper


def _reseal(root, cell, *, trace_plan=None):
    request = exporter.safe._json(root, "request.json")
    seal = exporter.safe._json(root, "request-seal.json")
    seal["request_sha256"] = exporter.safe._sha(exporter.safe._canonical(request))
    _write(root / "request-seal.json", seal)
    stage = exporter.safe._json(root, cell["stage"] + "/plan.json")
    stage["config"]["notes"]["request_sha256"] = seal["request_sha256"]
    if trace_plan is not None:
        _write(root / "source-trace-plan.json", trace_plan)
        stage["config"]["notes"]["source_trace_plan_sha256"] = exporter.safe._sha(
            (root / "source-trace-plan.json").read_bytes())
    stage["sha256"] = exporter.safe._sha(exporter.safe._canonical(stage["config"]))
    _write(root / cell["stage"] / "plan.json", stage)


@pytest.fixture
def traced(source):
    root, cell, _, card, _ = source
    output = root / cell["stage"] / "source-tools" / cell["cell_id"]
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
    wrapper = SourceTraceWrapper(output, source_task=ProbeTask(cell["scenario_id"], cell["task_id"]),
                                 role="source", max_diagnostic_phases=2)
    wrapper.bind_secret_filter(RejectingExactValueRunRecordSecretFilter())
    delegate = Delegate()
    delegate.agent_session_id = "session-one"
    session = wrapper(delegate).start_coding_task_session(StartCodingTaskSessionRequest(
        cell["run_id"], "memory-probe-v1-new-real-repo-exp-111", cell["task_id"], 1, "PUBLIC_ISSUE"))
    for number in (1, 2):
        phase = AgentPhaseRequest(f"run-one-attempt-{number}", "PROMPT_MUST_NOT_BE_EXPORTED", AttemptPolicy(3, 300))
        session.run_agent_phase(phase, Transport(AgentProcessResult(0, _stdout(
            {"type": "item.completed", "item": {"type": "reasoning", "text": "REASONING_PRIVATE_CANARY"}},
            {"type": "item.started", "item": {"type": "command_execution", "command": "public check", "status": "in_progress"}},
            _event(command="python public_check.py", output="observed failure" if number == 1 else "observed pass",
                   exit_code=1 if number == 1 else 0),
        ), "STDERR_PRIVATE_CANARY")))
    capture = AgentPhaseRequest("run-one-capture", "CAPTURE_PRIVATE_CANARY", AttemptPolicy(1, 90))
    session.run_agent_phase(capture, Transport(AgentProcessResult(0, _stdout(_event(command="CAPTURE_COMMAND_CANARY")), "")))
    # Exercise explicit admission of old immutable traces separately from the
    # new recorder's stronger run/session binding.
    index_path = output / "source-trace-index.json"
    index = json.loads(index_path.read_text())
    index.pop("source_identity", None)
    _write(index_path, index)
    request = exporter.safe._json(root, "request.json")
    request["source_trace"] = True
    _write(root / "request.json", request)
    seal = exporter.safe._json(root, "request-seal.json")
    helpers = {}
    for name in exporter._HELPERS:
        path = root / name
        if not path.exists():
            path.write_text("# frozen " + name + "\n")
        helpers[name] = exporter.safe._sha(path.read_bytes())
    seal.update(source_trace_enabled=True, execution_helpers=helpers)
    _write(root / "request-seal.json", seal)
    trace_plan = {"schema": "rsi-memory-v1.source-trace-plan/v1", "enabled": True,
        "interpretation": "Public tools only", "cells": {cell["cell_id"]: {
            "index": f"{cell['stage']}/source-tools/{cell['cell_id']}/source-trace-index.json",
            "limits": wrapper.limits}}}
    _reseal(root, cell, trace_plan=trace_plan)
    _write(root / "terminal.json", {"status": "finished", "completed_cells": 1, "recorded_cells": 1})
    return root, cell, card, output


def _pin(traced):
    return exporter.safe._sha((traced[3] / "source-trace-index.json").read_bytes())


def _build(traced, **kwargs):
    root, cell, _, _ = traced
    return exporter.build_source_evidence_with_tools(root, cell,
        production_allowlist=("package/core.py",), expected_trace_index_sha256=kwargs.pop("pin", _pin(traced)),
        allow_legacy_task_bound_trace=kwargs.pop("legacy", True), **kwargs)


def _trace_helper_inventory(traced, names):
    root = traced[0]
    helpers = {}
    for name in names:
        path = root / name
        if not path.exists():
            path.write_text("# frozen source tool unit helper " + name + "\n")
        helpers[name] = exporter.safe._sha(path.read_bytes())
    seal = exporter.safe._json(root, "request-seal.json")
    seal["execution_helpers"] = helpers
    _write(root / "request-seal.json", seal)


@pytest.mark.parametrize("extra", [set(), {"mechanisms.py"}])
def test_accepts_explicit_legacy_five_and_current_six_helper_histories(traced, extra):
    _trace_helper_inventory(traced, exporter._HELPERS | extra)
    tools = _build(traced)["public_tool_observations"]
    assert [record["exit_code"] for record in tools["records"]] == [1, 0]
    assert tools["trace_index_sha256"] == _pin(traced)


def test_authored_seven_helper_history_still_uses_original_source_admission(traced, authored_context):
    _, _, calls, issue = authored_context
    result = _build(traced)
    assert calls and result["public_issue"]["text"] == issue
    assert result["public_tool_observations"]["formal_submission_count"] == 2


def _task_environment_history(traced, monkeypatch):
    from tools.rsi_memory_study import task_environment
    root, cell, _, _ = traced
    selected = {"path": "artifacts/environment/unit.json", "sha256": "3" * 64}
    proof = {"schema": "unit-task-environment-proof", "proof_pin": "4" * 64}
    calls = []

    def verify(project_root, pin, **kwargs):
        assert pin == selected
        assert kwargs == {"expected_scenario_id": cell["scenario_id"], "expected_task_ids": (cell["task_id"],)}
        calls.append(pin)
        return proof

    monkeypatch.setattr(task_environment, "verify_task_environment", verify)
    request = exporter.safe._json(root, "request.json")
    request["task_environment"] = selected
    _write(root / "request.json", request)
    _write(root / "task-environment-admission.json", proof)
    stage = exporter.safe._json(root, cell["stage"] + "/plan.json")
    stage["config"]["notes"]["task_environment_admission_sha256"] = exporter.safe._sha(
        (root / "task-environment-admission.json").read_bytes())
    _write(root / cell["stage"] / "plan.json", stage)
    _trace_helper_inventory(traced, exporter._HELPERS | {"mechanisms.py", "task_environment.py"})
    _reseal(root, cell)
    return calls


def test_task_environment_seven_helper_history_rechecks_environment_and_all_pins(traced, monkeypatch):
    calls = _task_environment_history(traced, monkeypatch)
    result = _build(traced)
    assert calls
    tools = result["public_tool_observations"]
    assert tools["trace_index_sha256"] == _pin(traced)
    assert [record["exit_code"] for record in tools["records"]] == [1, 0]
    assert "PRIVATE_CANARY" not in json.dumps(result)


@pytest.mark.parametrize("change", ["unknown", "missing_trace", "new_helper_drift", "new_helper_missing", "proof_drift"])
def test_known_inventory_compatibility_does_not_admit_missing_unknown_or_drifted_inputs(traced, monkeypatch, change):
    root = traced[0]
    if change in {"unknown", "missing_trace"}:
        names = (exporter._HELPERS | {"unknown.py"} if change == "unknown"
                 else exporter._HELPERS - {"source_trace.py"})
        _trace_helper_inventory(traced, names)
    else:
        _task_environment_history(traced, monkeypatch)
        if change == "new_helper_drift":
            (root / "task_environment.py").write_text("changed helper\n")
        elif change == "new_helper_missing":
            (root / "task_environment.py").unlink()
        else:
            _write(root / "task-environment-admission.json", {"different_proof": True})
    with pytest.raises(exporter.SourceEvidenceError):
        _build(traced)


def _rewrite_index(traced, edit):
    path = traced[3] / "source-trace-index.json"
    value = json.loads(path.read_text())
    edit(value)
    _write(path, value)


def _rewrite_turn(traced, edit):
    path = traced[3] / "turn-01.public-tools.json"
    data = json.loads(path.read_text())
    edit(data)
    _write(path, data)
    raw = path.read_bytes()
    def update(index):
        meta = index["trace"]["turns"][0]
        meta.update(sha256=exporter.safe._sha(raw), expected_sha256=exporter.safe._sha(raw),
                    bytes=len(raw), records=exporter._without_text(data["records"]),
                    record_count=len(data["records"]))
    _rewrite_index(traced, update)


def test_exports_public_failures_separately_from_formal_submissions_and_is_writer_compatible(traced):
    result = _build(traced)
    tools = result["public_tool_observations"]
    assert tools["identity_assurance"] == "legacy_task_path_and_caller_index_pin_only"
    assert tools["formal_submission_count"] == 2 and tools["source_learning_episodes"] == 1
    assert [record["exit_code"] for record in tools["records"]] == [1, 0]
    assert tools["omissions"] == {"noncompleted_records": 2, "export_limit_records": 0}
    assert tools["authoritative_test_results_collected"] is False
    assert tools["capture_is_learning_episode"] is False
    assert [item["target_passed"] for item in result["attempts"]] == [False, True]
    assert "not_correctness_proof" in tools["evidence_kind"]
    assert result == _build(traced)
    encoded = source_evidence_bytes(traced[2], result)
    assert b"observed failure" in encoded and b"observed pass" in encoded
    assert b"PRIVATE_CANARY" not in encoded and b"CAPTURE_COMMAND_CANARY" not in encoded
    assert b"MUST_NOT_BE_EXPORTED" not in encoded
    assert "internal trial-and-error is unobserved" not in str(result["limitations"])


def test_legacy_requires_explicit_admission_but_recorded_identity_must_match(traced):
    with pytest.raises(exporter.SourceEvidenceError, match="legacy.*explicit"):
        _build(traced, legacy=False)
    _rewrite_index(traced, lambda value: value.update(source_identity={
        "run_id": "run-one", "agent_session_id": "session-one"}))
    assert _build(traced, legacy=False)["public_tool_observations"]["identity_assurance"].startswith("recorded_run_and_session")
    _rewrite_index(traced, lambda value: value["source_identity"].update(run_id="another-run"))
    with pytest.raises(exporter.SourceEvidenceError, match="run or session"):
        _build(traced, legacy=True)


@pytest.mark.parametrize("mutation", ["pin", "helper", "file", "plan", "no_optin", "terminal", "count", "identity"])
def test_rejects_unsealed_changed_or_incomplete_source_traces(traced, mutation):
    root, cell, _, output = traced
    if mutation == "pin":
        with pytest.raises(exporter.SourceEvidenceError, match="commitment"):
            _build(traced, pin="0" * 64)
        return
    if mutation == "helper":
        (root / "source_trace.py").write_text("changed")
    elif mutation == "file":
        path = output / "turn-01.public-tools.json"
        path.write_text(path.read_text() + " ")
    elif mutation == "plan":
        plan = exporter.safe._json(root, "source-trace-plan.json")
        plan["cells"][cell["cell_id"]]["index"] = "another-cell/source-trace-index.json"
        _reseal(root, cell, trace_plan=plan)
    elif mutation == "no_optin":
        request = exporter.safe._json(root, "request.json")
        request.pop("source_trace")
        _write(root / "request.json", request)
        _reseal(root, cell)
    elif mutation == "terminal":
        _write(root / "terminal.json", {"status": "running", "completed_cells": 1, "recorded_cells": 1})
    elif mutation == "count":
        _rewrite_index(traced, lambda value: value.update(diagnostic_phases_observed=1))
    elif mutation == "identity":
        _rewrite_index(traced, lambda value: value["source_task"].update(coding_task_id="future-target"))
    with pytest.raises(exporter.SourceEvidenceError):
        _build(traced)


@pytest.mark.parametrize("mutation", ["reasoning", "text_hash", "text_count", "ordering", "type"])
def test_rejects_nonwhitelisted_or_inconsistent_projection_even_if_files_rehashed(traced, mutation):
    def edit(data):
        record = data["records"][1]
        if mutation == "reasoning":
            record["reasoning"] = "PRIVATE_CANARY"
        elif mutation == "text_hash":
            record["command"]["sha256"] = "0" * 64
        elif mutation == "text_count":
            record["command"]["retained_bytes"] += 1
        elif mutation == "ordering":
            record["source_line"] = data["records"][0]["source_line"]
        else:
            record["event"] = []
    _rewrite_turn(traced, edit)
    with pytest.raises(exporter.SourceEvidenceError):
        _build(traced)


def test_rejects_symlinked_tool_file(traced):
    root, _, _, output = traced
    path = output / "turn-01.public-tools.json"
    original = root / "aliased-tool-file.json"
    path.rename(original)
    path.symlink_to(original)
    with pytest.raises(exporter.SourceEvidenceError):
        _build(traced)


@pytest.mark.parametrize("count,field_bytes", [(20, 6000), (100, 1)])
def test_export_bounds_and_additional_truncation_are_explicit(traced, count, field_bytes):
    def edit(data):
        template = deepcopy(data["records"][1])
        text = "x" * field_bytes
        template["aggregated_output"] = dict(text=text, original_bytes=field_bytes,
            retained_bytes=field_bytes, truncated=False, sha256=exporter.safe._sha(text.encode()))
        data["records"] = []
        for line in range(1, count + 1):
            record = deepcopy(template)
            record["source_line"] = line
            data["records"].append(record)
    _rewrite_turn(traced, edit)
    tools = _build(traced)["public_tool_observations"]
    assert len(exporter.safe._canonical(tools)) <= exporter.MAX_EXPORT_BYTES
    assert len(tools["records"]) <= exporter.MAX_EXPORT_RECORDS
    assert tools["omissions"]["export_limit_records"] > 0
    first = tools["records"][0]["aggregated_output"]
    assert first["recorder_retained_bytes"] == field_bytes
    assert first["retained_bytes"] == min(field_bytes, exporter.MAX_EXPORT_FIELD_BYTES)
    assert first["recorder_truncated"] is False
    assert first["truncated"] is (field_bytes > exporter.MAX_EXPORT_FIELD_BYTES)
