"""Independent MED/target-only/causal-bank proofs, entirely fake local metadata."""
from copy import deepcopy
import json

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_medium_sequence_workflow as flow
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import write_transferable_memory_card
from tools.rsi_memory_study import multirepo_audit as audit, multirepo_inventory as inventory
from tools.rsi_memory_study import run_sequence as old_runner
from test_rsi_memory_sequence import fixture as low_fixture, card, write


def schedule(spec):
    triples = [(spec.task_ids[0], 1, "memory"), (spec.task_ids[1], 2, "memory"),
               (spec.task_ids[1], 2, "none")] if spec.qualification else [
        (task, pos, arm) for pos, task in enumerate(spec.task_ids, 1)
        for arm in (("none", "memory") if pos % 2 else ("memory", "none"))]
    return [dict(cell_id=f"{pos}-{arm}", scenario_id=spec.scenario_id, task_id=task,
                 position=pos, arm=arm, role="source" if arm == "memory" else "target")
            for task, pos, arm in triples]


def sync(f):
    output, row, cell, t, selection, spec = f
    meta = t["agent_workflow"]
    meta["receipt_sha256"] = write(meta["receipt_path"], meta["observed_receipt"])


def fixture(tmp_path, monkeypatch, *, memory=False, capture=False, quality=True):
    output, row, cell, t, _ = low_fixture(tmp_path, monkeypatch, capture=capture, quality=quality)
    spec = inventory.qualification_spec()
    monkeypatch.setattr(audit, "ROOT", output.parents[2])
    public = "Public normalize_path request café."
    base_dir = audit.ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios" / spec.scenario_id / "public/coding_tasks"
    for task in spec.task_ids:
        (base_dir / (task + ".md")).write_text(public)
    rows = schedule(spec)
    current = rows[1 if memory or capture else 2]
    current["cell_id"] = "cell"
    row.clear(); row.update(current)
    cell.update(row)
    t["provenance"]["coding_task_id"] = row["task_id"]
    t["provenance"]["agent_image"] = spec.image_content_id
    r = t["agent_workflow"]["observed_receipt"]
    r.update(schema=flow.RECEIPT_SCHEMA, workflow=flow.workflow_descriptor(flow.workflow_selection()),
             repo_spec=spec.metadata(), coding_task_id=row["task_id"])
    shared = t["phases"][0]["workflow_shared_phase"]
    shared.update(workflow_id=flow.WORKFLOW_ID, coding_task_id=row["task_id"], max_provider_requests_per_attempt=300)
    entries, cells = [], []
    if memory:
        c = card(spec.task_ids[0], "prior-card")
        relative = "source/memories/prior.json"
        write_transferable_memory_card(output, relative, c)
        source = dict(rows[0], run_id="prior-run", memory_file=relative,
            sequence_audit={"schema": audit.SCHEMA, "proof_valid": True, "capture_admitted": True, "joint_success": True})
        cells.append(source)
        entries = [dict(old_runner.bank_record(c, source, source), source_scenario_id=spec.scenario_id)]
    selected, body, selection = old_runner.choose_memory(entries, public, lambda s: s.split())
    cell["bank"] = selection
    if body:
        path = output / cell["stage"] / "exposures/cell.txt"
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text(body)
    incoming = public + (flow.MEMORY_PREFIX + body if body else "")
    baseline = incoming + flow._repo_base_suffix(spec)
    r.update(public_input_sha256=audit._sha(public), public_input_bytes=len(public.encode()),
        original_input_sha256=audit._sha(incoming), original_input_bytes=len(incoming.encode()),
        baseline_input_sha256=audit._sha(baseline), baseline_input_bytes=len(baseline.encode()),
        memory={"body_sha256":audit._sha(body) if body else None, "body_bytes":len(body.encode()),
                "selected_memory_ids":[c.memory_id for c in selected], "manifest_sha256":audit._canonical(selection),
                "native_argument_inclusion":bool(body)})
    diagnostic_path = output / cell["stage"] / "diagnostics/cell.json"
    diagnostics = json.loads(diagnostic_path.read_text())
    for i, suffix in enumerate((flow.IMPLEMENTATION_SUFFIX, flow.REVIEW_SUFFIX)):
        full = baseline + suffix
        st = r["stages"][i]; pair = st["input_pairing"]; native = st["native_process"]
        pair.update(baseline_input_sha256=audit._sha(baseline), baseline_input_bytes=len(baseline.encode()),
            session_start_input_sha256=audit._sha(full), initial_phase_input_sha256=audit._sha(full),
            session_start_input_bytes=len(full.encode()), initial_phase_input_bytes=len(full.encode()))
        native.update(input_sha256=audit._sha(full), input_bytes=len(full.encode()))
        obs = native["claude_review_native"]
        obs.update(schema=flow.NATIVE_OBSERVATION_SCHEMA,
            scope="native_CLI_session_and_usage; actual_MEDIUM3_requires_separate_gateway_evidence",
            input_sha256=audit._sha(full), input_bytes=len(full.encode()))
        shared["transcripts"][i].update(input_sha256=audit._sha(full), input_bytes=len(full.encode()), claude_review_native=deepcopy(obs))
        process = diagnostics["processes"][i]
        process.pop("claude_review_native", None)
        process["stdout_sha256"] = obs["stream_sha256"]
        process["claude_public_native_argument"] = {"input_sha256":audit._sha(full),"input_bytes":len(full.encode())}
    if capture and quality:
        cap = r["capture"]["native_process"]
        obs = cap.pop("claude_sequence_capture_native")
        obs.update(schema=flow.CAPTURE_OBSERVATION_SCHEMA,
                   scope="continued_review_CLI_session_and_usage; success_readonly_MEDIUM90_proven_externally")
        cap["claude_medium_sequence_capture_native"] = obs
        diagnostics["processes"][2]["stdout_sha256"] = obs["stream_sha256"]
        captured = card(row["task_id"], "captured-med")
        relative = cell["stage"] + "/memories/medium.json"
        write_transferable_memory_card(output, relative, captured)
        cell["memory_file"] = relative
        t["capture_card"]["content_sha256"] = captured.content_sha256
    for phase in t["phases"]:
        if "gateway_runtime" in phase:
            phase["gateway_runtime"]["parameters"] = dict(audit.PARAMETERS)
    t["agent_workflow"]["configured"] = r["workflow"]
    plan_path = output / cell["stage"] / "plan.json"
    plan = json.loads(plan_path.read_text())["config"]
    old_key = next(iter(plan["task_commitments"]))
    key = spec.scenario_id + "/" + row["task_id"]
    plan["task_commitments"] = {key:plan["task_commitments"][old_key]}
    plan["image"] = spec.image_content_id
    plan["budget"].update(source_max_attempts=1, evaluation_timeout_seconds=180)
    expected_path = output / "expected-task-semantics.json"
    expected = json.loads(expected_path.read_text())
    semantics_sha = write(expected_path, {spec.scenario_id + "/" + task:next(iter(expected.values())) for task in spec.task_ids})
    plan["notes"]["expected_task_semantics_sha256"] = semantics_sha
    source_path = audit.ROOT / "src/frozen.py"
    source_path.parent.mkdir(parents=True); source_path.write_text("# independent fake source\n")
    relative = "src/frozen.py"
    pins = {relative:audit._sha(source_path.read_bytes())}
    archived = output / "source-archive" / relative
    archived.parent.mkdir(parents=True); archived.write_bytes(source_path.read_bytes())
    fake_inventory = {"repo_spec":spec.metadata(), "public_tasks":{task:audit._sha(public) for task in spec.task_ids}}
    monkeypatch.setattr(inventory, "verify_repo_files", lambda _: deepcopy(fake_inventory))
    config = {"repo_spec":spec.metadata(), "assignments":rows, "qualification":True, "profile_id":flow.PROFILE_ID,
              "agent_workflow":flow.workflow_selection(), "max_requests_per_phase":300}
    plan["notes"]["sequence_config_sha256"] = audit._canonical(config)
    write(plan_path, {"config":plan})
    write(output / "sequence-seal.json", {"config":config, "config_sha256":audit._canonical(config),
        "source_pins":pins, "source_pins_sha256":audit._canonical(pins), "inventory":fake_inventory,
        "expected_task_semantics_sha256":semantics_sha})
    write(diagnostic_path, diagnostics); write(output / "cells.json", cells + [cell])
    f = (output, row, cell, t, selection, spec)
    sync(f)
    return f


def set_quality(f, target, regression):
    f[2].update(target_pass=target, regression_pass=regression)
    f[3]["attempts"][0].update(target_passed=target, regression_passed=regression)


def test_target_pass_regression_fail_is_success_and_cannot_capture(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch, capture=True, quality=False)
    set_quality(f, True, False)
    got = audit.audit_cell(*f)
    assert got["proof_valid"] and got["formal_evidence_valid"], got
    assert got["target_success"] and got["target_status"] == "pass"
    assert got["regression_pass"] is False and got["regression_status"] == "fail"
    assert not got["joint_success"] and not got["capture_admitted"]


def test_regression_only_change_never_changes_target_success(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    before = audit.audit_cell(*f)
    set_quality(f, True, False)
    after = audit.audit_cell(*f)
    assert before["target_success"] is after["target_success"] is True, (before, after)
    assert before["joint_success"] and not after["joint_success"]


@pytest.mark.parametrize("memory,capture", [(False,False),(True,False),(False,True),(True,True)])
def test_complete_med_input_and_dualpass_capture(tmp_path, monkeypatch, memory, capture):
    f = fixture(tmp_path, monkeypatch, memory=memory, capture=capture)
    got = audit.audit_cell(*f)
    assert got["proof_valid"] and got["target_success"] and got["joint_success"], got
    assert got["capture_admitted"] is capture, got


@pytest.mark.parametrize("damage", ["cleanup", "wire_low", "old_schema", "input_join", "snapshot", "inventory", "new_source", "archive", "wrong_repo", "semantics_pin"])
def test_incomplete_evidence_preserves_raw_results_as_unknown(tmp_path, monkeypatch, damage):
    f = fixture(tmp_path, monkeypatch, memory=True)
    output, row, cell, t, selection, spec = f
    r = t["agent_workflow"]["observed_receipt"]
    if damage == "cleanup":cell["cleanup_proven"] = False
    elif damage == "wire_low":t["phases"][0]["gateway_runtime"]["parameters"]["effort"] = "low"
    elif damage == "old_schema":r["stages"][0]["native_process"]["claude_review_native"]["schema"] = "rsi-memory-v1.claude-review-native/v1"
    elif damage == "input_join":
        path = output / cell["stage"] / "diagnostics/cell.json"; d = json.loads(path.read_text())
        d["processes"][0]["claude_public_native_argument"]["input_sha256"] = "0"*64; write(path,d)
    elif damage == "snapshot":t["attempts"][0]["evaluated_snapshot_sha256"] = "0"*64
    elif damage == "inventory":
        path = output / "sequence-seal.json"; d = json.loads(path.read_text()); d["inventory"]["public_tasks"].pop(spec.task_ids[0]); write(path,d)
    elif damage == "new_source":(audit.ROOT / "src/new.py").write_text("# added after seal\n")
    elif damage == "archive":(output / "source-archive/src/frozen.py").write_text("# changed\n")
    elif damage == "semantics_pin":
        path = output / "sequence-seal.json"; d = json.loads(path.read_text()); d["expected_task_semantics_sha256"] = "0"*64; write(path,d)
    else:selection["bank_before"][0]["source_scenario_id"] = "another-repository"
    sync(f); got = audit.audit_cell(*f)
    assert not got["proof_valid"] and not got["target_success"], got
    assert got["target_pass"] is got["regression_pass"] is True
    assert got["target_status"] == got["regression_status"] == "unknown"


def test_capture_failure_does_not_erase_valid_target(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch, capture=True)
    f[3]["phases"][2]["capture_evidence"]["read_only_workspace_lease_closed"] = False
    got = audit.audit_cell(*f)
    assert got["proof_valid"] and got["target_success"] and got["joint_success"], got
    assert not got["capture_admitted"] and got["capture_issues"]


def capture_timeout(f):
    cell, t = f[2:4]
    phase = t["phases"][2]
    steps = [{"step": name, "status": "completed", "started_monotonic": 1090. + i,
        "deadline_monotonic": 1097.5 + i, "ended_monotonic": 1090.5 + i}
        for i, name in enumerate(("cancel", "stop", "reap", "drain"))]
    phase.update(result="LearningOperationStopped", elapsed_seconds=94., operation_stop={
        "phase": "capture", "clock_domain_id": "learning-operation-supervisor-monotonic",
        "started_monotonic": 1000., "stopped_monotonic": 1090., "deadline_monotonic": 1090.,
        "lifecycle": {"evidence_id": cell["run_id"] + "-capture-stop", "phase": "capture",
            "steps": steps, "aggregate_started_monotonic": 1090., "aggregate_deadline_monotonic": 1120.}})
    phase.pop("capture_evidence", None)
    t.pop("capture_candidate_unchanged", None)
    t.pop("capture_card", None)
    t["agent_workflow"]["observed_receipt"]["capture"].update(completed=False, failed=True, native_process={})
    cell.update(status="timeout", failure_reason="capture_failed", target_pass=None,
                regression_pass=None, memory_written=False, memory_file=None)


@pytest.mark.parametrize("damage", [None, "phase", "deadline", "scope", "lifecycle", "premature_lifecycle", "premature_first_step", "missing_stop", "cleanup", "card"])
def test_closed_capture_timeout_preserves_prior_formal_credit_without_admitting_card(tmp_path, monkeypatch, damage):
    f = fixture(tmp_path, monkeypatch, capture=True)
    capture_timeout(f)
    cell, t = f[2:4]
    phase = t["phases"][2]
    if damage == "phase": phase["operation_stop"]["phase"] = "evaluation"
    elif damage == "deadline": phase["operation_stop"]["deadline_monotonic"] -= 1
    elif damage == "scope": phase["operation_stop"]["lifecycle"]["evidence_id"] = "foreign-capture-stop"
    elif damage == "lifecycle": phase["operation_stop"]["lifecycle"]["steps"][-1]["status"] = "operation_failed"
    elif damage == "premature_lifecycle":
        life = phase["operation_stop"]["lifecycle"]
        for key in ("aggregate_started_monotonic", "aggregate_deadline_monotonic"): life[key] -= 200
        for step in life["steps"]:
            for key in ("started_monotonic", "deadline_monotonic", "ended_monotonic"): step[key] -= 200
    elif damage == "premature_first_step":
        for step in phase["operation_stop"]["lifecycle"]["steps"]:
            for key in ("started_monotonic", "deadline_monotonic", "ended_monotonic"): step[key] -= 1
    elif damage == "missing_stop": phase.pop("operation_stop")
    elif damage == "cleanup": t["cleanup_proven"] = False
    elif damage == "card": cell.update(memory_written=True, memory_file="not-an-admitted-card.json")
    sync(f)
    got = audit.audit_cell(*f)
    assert got["proof_valid"] is (damage is None), got
    assert got["target_success"] is (damage is None), got
    assert not got["capture_admitted"], got
    assert got["target_pass"] is got["regression_pass"] is True
    if damage is None:
        assert got["formal_evidence_valid"] and got["capture_budget_stop_proven"], got
        assert got["capture_issues"] and got["quality_status"] == "evaluated", got
    assert cell["status"] == "timeout"  # Preserve the raw capture failure category.


def stop(f):
    cell, t = f[2:4]
    wire = deepcopy(t["phases"][0]["gateway_runtime"])
    wire["evidence_source"] = "stopped_active_diagnostic_phase"
    evidence = {"reason":"absolute_timeout", "started_monotonic":1., "stopped_monotonic":901.,
        "absolute_timeout_seconds":900, "no_progress_timeout_seconds":800, "absolute_deadline_monotonic":901.,
        "inactivity_deadline_monotonic":1000., "last_trusted_progress_sequence_number":1,
        "last_trusted_progress_monotonic":200., "last_trusted_progress_kind":"model_response_completed"}
    steps = [{"step":name,"status":"completed","started_monotonic":902.+i,"deadline_monotonic":932.+i,
        "ended_monotonic":902.5+i,"agent_close_failure":None} for i,name in enumerate(("revoke","stop","reap","drain"))]
    lifecycle = {"steps":steps,"evidence_id":"stop-close","aggregate_started_monotonic":902.,"aggregate_deadline_monotonic":1022.}
    t["phases"] = [{"stage":"diagnostic","result":"DiagnosticStopped", "stop_evidence":evidence,
        "stop_lifecycle":lifecycle,"gateway_runtime":wire}, {"stage":"close","result":"LearningOperationCompleted"}]
    t["attempts"] = [{"attempt_id":"attempt"}]
    cell.update(status="timeout", target_pass=None, regression_pass=None, memory_written=False, memory_file=None)


@pytest.mark.parametrize("damage", [None, "future", "foreign", "none_leak", "close"])
def test_budget_stop_keeps_quality_unknown_and_still_audits_bank(tmp_path, monkeypatch, damage):
    f = fixture(tmp_path, monkeypatch, memory=True)
    stop(f)
    if damage == "future":f[4]["bank_before"][0]["source_position"] = 2
    elif damage == "foreign":f[4]["bank_before"][0]["source_scenario_id"] = "foreign"
    elif damage == "none_leak":f[1]["arm"] = f[2]["arm"] = "none"
    elif damage == "close":f[3]["phases"][0]["stop_lifecycle"]["steps"][-1]["status"] = "operation_failed"
    got = audit.audit_cell(*f)
    assert got["proof_valid"] is (damage is None), got
    assert not got["target_success"] and not got["capture_admitted"]
    assert got["target_pass"] is None and got["regression_status"] == "unknown"


@pytest.mark.parametrize("repo_id,count", [("sympy",10),("sphinx",16),("pandas",3),("xarray",2)])
def test_formal_cover_is_complete_per_repo_not_hardcoded_ten(repo_id, count):
    spec = inventory.repo_spec(repo_id); rows = schedule(spec)
    assert len(rows) == 2*count and audit._registered_cover(rows, spec)
    assert not audit._registered_cover(rows[:-1], spec)
    rows[-1]["position"] = True
    assert not audit._registered_cover(rows, spec)


def test_close_keeps_missing_registered_cells_and_changed_sources_visible(tmp_path, monkeypatch):
    f = fixture(tmp_path, monkeypatch)
    output, _, cell, _, _, spec = f
    seal = json.loads((output / "sequence-seal.json").read_text()); rows = seal["config"]["assignments"]
    proof = audit.audit_cell(*f); cell["sequence_audit"] = proof
    sha = write(output / "cells.json", [cell])
    write(output / "sequence-closed.json", {"status":"COMPLETED","completed_cells":1,"expected_cells":3,"cells_sha256":sha})
    got = audit.audit_sequence(output, rows, [cell], spec)
    assert not got["proof_valid"] and "closed_assignment_cover_unproven" in got["issues"]
    assert got["registered_cells"] == 3 and got["recorded_cells"] == 1
