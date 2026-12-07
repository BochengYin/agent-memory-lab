"""Online-bank and independently joined metadata fixtures; no provider/Docker."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_sequence_workflow as flow
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory, write_transferable_memory_card,
)
from tools.rsi_memory_study import run_sequence as runner, sequence_audit as audit
from test_rsi_claude_review_workflow_report import _fixture as old_fixture


def write(path, value):
    path=Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, ensure_ascii=False))
    return audit._sha(path.read_bytes())


def card(task="exp-18199", name="lesson-1"):
    return TransferableLessonMemory(memory_id=name, source_task_id=task, source_revision="public-revision",
        invariant="Normalization preserves the publicly declared domain.", concepts=("normalize_path",),
        affected_surfaces=("public normalizer",), trigger="A normalizer request.",
        verification_contexts=("plain string inputs", "public callers"), change_summary="Preserved declared input rules.",
        preserve="Unrelated behavior.", do_not_apply_when="No normalization is requested.",
        source_target_passed=True, source_regression_passed=True, source_outcome="first_try_success")


def fixture(tmp_path, monkeypatch, *, memory=False, capture=False, quality=True):
    f = old_fixture(tmp_path, quality=quality)
    output, t, row, cell = f["directory"], f["telemetry"], f["assignment"], f["actual"]
    monkeypatch.setattr(audit, "ROOT", output.parents[2])
    row.update(position=2, arm="memory" if memory or capture else "none")
    cell.update(row, stage=f["request"]["stage"], source=capture)
    t.update(source=capture,success_capture=capture)
    public_path = audit.ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios" / row["scenario_id"] / "public/coding_tasks" / (row["task_id"] + ".md")
    public_path.write_text("Public normalize_path request café.")
    entries = []
    old_cells = []
    if memory:
        c = card("numeric-source-v1")
        relative = "stage-source/memories/prior.json"
        write_transferable_memory_card(output, relative, c)
        source = dict(cell_id="prior", task_id=c.source_task_id, arm="memory", position=1, run_id="prior-run",
                      memory_file=relative, sequence_audit={"capture_admitted": True})
        old_cells.append(source)
        entries = [runner.bank_record(c, source, source)]
    selected, body, facts = runner.choose_memory(entries, public_path.read_text(), lambda s: list(s.split()))
    cell["bank"] = facts
    if body:
        p = output / cell["stage"] / "exposures" / (row["cell_id"] + ".txt")
        p.parent.mkdir(parents=True, exist_ok=True);p.write_text(body)
    r = t["agent_workflow"]["observed_receipt"]
    public = public_path.read_text();incoming = public + (flow.MEMORY_PREFIX + body if body else "");base = incoming + flow.BASE_SUFFIX
    r.update(schema=flow.RECEIPT_SCHEMA, workflow=flow.workflow_descriptor(flow.workflow_selection()),
        public_input_sha256=audit._sha(public), public_input_bytes=len(public.encode()),
        original_input_sha256=audit._sha(incoming), original_input_bytes=len(incoming.encode()),
        baseline_input_sha256=audit._sha(base), baseline_input_bytes=len(base.encode()),
        memory={"body_sha256":audit._sha(body) if body else None,"body_bytes":len(body.encode()),
                "selected_memory_ids":[c.memory_id for c in selected],"manifest_sha256":audit._canonical(facts),"native_argument_inclusion":bool(body)},
        capture={"enabled":capture,"phase_call_count":0,"completed":False,"failed":False})
    shared = t["phases"][0]["workflow_shared_phase"];shared["workflow_id"] = flow.WORKFLOW_ID
    dpath = output / cell["stage"] / "diagnostics" / (row["cell_id"] + ".json")
    diagnostics = json.loads(dpath.read_text())
    for i,suffix in enumerate((flow.IMPLEMENTATION_SUFFIX,flow.REVIEW_SUFFIX)):
        full = base + suffix;st=r["stages"][i];pair=st["input_pairing"];native=st["native_process"]
        pair.update(baseline_input_sha256=audit._sha(base),baseline_input_bytes=len(base.encode()),
            session_start_input_sha256=audit._sha(full),initial_phase_input_sha256=audit._sha(full),
            session_start_input_bytes=len(full.encode()),initial_phase_input_bytes=len(full.encode()))
        native.update(input_sha256=audit._sha(full),input_bytes=len(full.encode()))
        native["claude_review_native"].update(input_sha256=audit._sha(full),input_bytes=len(full.encode()))
        obs=deepcopy(native["claude_review_native"])
        shared["transcripts"][i].update(input_sha256=audit._sha(full),input_bytes=len(full.encode()),claude_review_native=obs)
        diagnostics["processes"][i]["claude_review_native"]=deepcopy(obs)
    meta=t["agent_workflow"];meta["configured"]=r["workflow"]
    if capture and quality:
        from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import build_transferable_capture_prompt
        from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import CAPTURE_WORKSPACE_PATH
        prompt=build_transferable_capture_prompt(output_path=str(CAPTURE_WORKSPACE_PATH),source_outcome="first_try_success")
        obs=deepcopy(r["stages"][1]["native_process"]["claude_review_native"])
        obs.update(schema=flow.CAPTURE_OBSERVATION_SCHEMA,first_session_id_flag=False,resume=True,
                   scope="continued_review_CLI_session_and_usage; success_readonly_LOW90_proven_externally",
                   input_sha256=audit._sha(prompt),input_bytes=len(prompt.encode()))
        r["capture"].update(phase_call_count=1,completed=True,capture_id="run-capture",input_sha256=audit._sha(prompt),input_bytes=len(prompt.encode()),
            review_child_session_id=r["stages"][1]["input_pairing"]["child_session_id"],
            native_process={"transport_returned":True,"exit_code":0,"claude_sequence_capture_native":obs})
        ev={"capture_id":"run-capture","task_position":1,"source_attempt_id":"attempt","source_feedback_id":"validated-success:evaluation",
            "agent_session_id":t["session_id"],"read_only_workspace_lease_id":"lease","read_only_workspace_enforcement_evidence_id":"enforcement",
            "candidate_write_attempt_count":0,"candidate_tree_before_sha256":"d"*64,"candidate_tree_after_sha256":"d"*64,
            "absolute_timeout_seconds":90,"reasoning_effort":"low"}
        for k in ("read_only_workspace_lease_activated_before_agent","candidate_write_capability_absent_throughout","read_only_workspace_lease_closed","grant_revoked","process_reaped","streams_drained"):ev[k]=True
        t["phases"].insert(2,{"stage":"capture","result":"LearningOperationCompleted","elapsed_seconds":90.05,
            "capture_evidence":ev,"capture_prompt_sha256":audit._sha(prompt),"gateway_runtime":deepcopy(t["phases"][0]["gateway_runtime"])})
        diagnostics["processes"].append({"status":"returned","exit_code":0,"stdout_bytes":obs["stream_bytes"]})
        captured=card(row["task_id"],"new-card");relative=cell["stage"]+"/memories/cell.json"
        write_transferable_memory_card(output,relative,captured);cell["memory_file"]=relative
        t.update(capture_candidate_unchanged=True,capture_card={"content_sha256":captured.content_sha256})
    meta["receipt_sha256"]=write(meta["receipt_path"],r)
    write(dpath,diagnostics);write(output/"cells.json",old_cells+[cell])
    attempt=t["attempts"][0];semantic=attempt["evaluation_semantic_commitment"]
    pre={row["scenario_id"]+"/"+row["task_id"]:{"source_revision":t["provenance"]["source_revision"],
        "fixed_evaluation":{k:v for k,v in semantic.items() if k!="evaluation_request_context_sha256"}}}
    sha=write(output/"expected-task-semantics.json",pre)
    f["plan"]["notes"]["expected_task_semantics_sha256"]=sha
    write(output/cell["stage"]/"plan.json",{"config":f["plan"]})
    write(output/cell["stage"]/"work"/row["cell_id"]/"probe-binding.json",{"run":{
        "scenario_content_sha256":t["provenance"]["scenario_content_sha256"],
        "positions":[{"evaluation_semantic_commitment":semantic}]}})
    return output,row,cell,t,facts


def sync_receipt(f):
    t=f[3];meta=t["agent_workflow"];meta["receipt_sha256"]=write(meta["receipt_path"],meta["observed_receipt"])


def test_complete_twenty_position_schedule_is_paired_and_alternating():
    rows=runner.assignments()
    assert len(rows)==20 and len({r["cell_id"] for r in rows})==20
    for i,task in enumerate(runner.TASKS,1):
        pair=rows[2*i-2:2*i]
        assert [r["task_id"] for r in pair]==[task,task]
        assert [r["arm"] for r in pair]==(["none","memory"] if i%2 else ["memory","none"])


def test_bank_uses_only_matching_prior_whole_cards_and_never_mutates():
    entries=[{"card":card(name="card-"+str(i)),"source_position":i} for i in range(1,4)]
    before=deepcopy(entries)
    selected,body,facts=runner.choose_memory(entries,"normalize_path",lambda s:s.split())
    assert [c.memory_id for c in selected]==["card-1","card-2"] and facts["bank_size_before"]==3
    assert entries==before and body
    assert runner.choose_memory(entries,"unrelated",lambda s:s.split())[:2]==((),"")
    selected,body,facts=runner.choose_memory(entries,"normalize_path",lambda s:[0]*2049)
    assert not selected and body=="" and len(facts["dropped_for_budget"])==2


@pytest.mark.parametrize("damage",["NONE","future","lineage"])
def test_causal_bank_rejects_none_leak_future_and_foreign_card(damage):
    c=card();bank=[{"card":c,"source_position":1,"source_task_id":c.source_task_id}]
    row={"arm":"memory","position":2}
    if damage=="NONE":row["arm"]="none"
    elif damage=="future":bank[0]["source_position"]=2
    else:bank[0]["source_task_id"]="different"
    with pytest.raises(ValueError):runner.check_bank(bank,row)


@pytest.mark.parametrize("memory,capture",[(False,False),(True,False),(False,True),(True,True)])
def test_complete_input_quality_and_capture_are_distinct(tmp_path,monkeypatch,memory,capture):
    f=fixture(tmp_path,monkeypatch,memory=memory,capture=capture)
    got=audit.audit_cell(*f)
    assert got["proof_valid"],got
    assert got["verified_quality_pass"] and got["delivery_proven"]
    assert got["capture_admitted"] is capture,got


def test_quality_failure_keeps_valid_proof_and_never_captures(tmp_path,monkeypatch):
    f=fixture(tmp_path,monkeypatch,capture=True,quality=False);got=audit.audit_cell(*f)
    assert got["proof_valid"] and got["target_pass"] is False and got["regression_pass"] is True
    assert not got["verified_quality_pass"] and not got["capture_admitted"]


@pytest.mark.parametrize("damage",["wire","bool_budget","second_output","same_session","body","snapshot","fixed5","cleanup","extra_process"])
def test_missing_or_conflicting_execution_cannot_promote_quality(tmp_path,monkeypatch,damage):
    f=fixture(tmp_path,monkeypatch,memory=True);output,row,cell,t,facts=f
    shared=t["phases"][0]["workflow_shared_phase"];receipt=t["agent_workflow"]["observed_receipt"]
    if damage=="wire":t["phases"][0]["gateway_runtime"]["parameters"]["effort"]="high"
    elif damage=="bool_budget":shared["max_concurrent_provider_requests"]=True
    elif damage=="second_output":receipt["stages"][1]["native_process"]["claude_review_native"]["result_output_tokens"]=0
    elif damage=="same_session":receipt["stages"][1]["input_pairing"]["child_session_id"]=receipt["stages"][0]["input_pairing"]["child_session_id"]
    elif damage=="body":receipt["memory"]["body_sha256"]="0"*64
    elif damage=="snapshot":t["attempts"][0]["evaluated_snapshot_sha256"]="0"*64
    elif damage=="fixed5":t["attempts"][0]["evaluation_semantic_commitment"]["invocation_plan_sha256"]="0"*64
    elif damage=="cleanup":cell["cleanup_proven"]=False
    else:
        p=output/cell["stage"]/"diagnostics/cell.json";d=json.loads(p.read_text());d["processes"].append({});write(p,d)
    sync_receipt(f);got=audit.audit_cell(*f)
    assert not got["proof_valid"] and not got["verified_quality_pass"] and got["raw_quality_pass"],got


@pytest.mark.parametrize("damage",["candidate_changed","wrong_feedback","no_capture_usage","capture_not_closed","missing_evidence","missing_third_process"])
def test_bad_capture_preserves_coding_verdict_but_cannot_enter_bank(tmp_path,monkeypatch,damage):
    f=fixture(tmp_path,monkeypatch,capture=True);output,row,cell,t,facts=f
    phase=t["phases"][2];receipt=t["agent_workflow"]["observed_receipt"]
    if damage=="candidate_changed":phase["capture_evidence"]["candidate_tree_after_sha256"]="0"*64
    elif damage=="wrong_feedback":phase["capture_evidence"]["source_feedback_id"]="wrong"
    elif damage=="no_capture_usage":receipt["capture"]["native_process"]["claude_sequence_capture_native"]["result_output_tokens"]=0
    elif damage=="capture_not_closed":phase["capture_evidence"]["read_only_workspace_lease_closed"]=False
    elif damage=="missing_evidence":phase.pop("capture_evidence")
    else:
        p=output/cell["stage"]/"diagnostics/cell.json";d=json.loads(p.read_text());d["processes"].pop();write(p,d)
    sync_receipt(f);got=audit.audit_cell(*f)
    assert got["verified_quality_pass"] and got["raw_quality_pass"] and not got["capture_admitted"] and got["capture_issues"],got


def test_prior_card_without_own_successful_admission_is_rejected(tmp_path,monkeypatch):
    f=fixture(tmp_path,monkeypatch,memory=True);p=f[0]/"cells.json";cells=json.loads(p.read_text())
    cells[0]["sequence_audit"]["capture_admitted"]=False;write(p,cells)
    got=audit.audit_cell(*f)
    assert not got["proof_valid"] and not got["capture_admitted"]


def test_mismatched_capture_configuration_cannot_retain_bank_admission(tmp_path,monkeypatch):
    f=fixture(tmp_path,monkeypatch,capture=True)
    f[3]["agent_workflow"]["observed_receipt"]["capture"]["enabled"]=False
    sync_receipt(f);got=audit.audit_cell(*f)
    assert not got["proof_valid"] and not got["verified_quality_pass"] and not got["capture_admitted"]


@pytest.mark.parametrize("damage",[None,"incomplete_close","wrong_deadline"])
def test_typed_budget_stop_is_unevaluated_and_does_not_require_two_completed_roles(tmp_path,damage):
    wire={"status":"observed","requested_model_id":"claude-sonnet-5","resolved_model_id":"claude-sonnet-5",
        "parameters":dict(audit.PARAMETERS),"inference_parameter_capture_complete":True,"model_request_count":10,
        "inference_request_count":10,"content_sha256":"a"*64,"evidence_source":"stopped_active_diagnostic_phase"}
    stop={"reason":"absolute_timeout","started_monotonic":1.,"stopped_monotonic":901.,"absolute_timeout_seconds":900,
        "no_progress_timeout_seconds":800,"absolute_deadline_monotonic":901.,"inactivity_deadline_monotonic":1000.,
        "last_trusted_progress_sequence_number":1,"last_trusted_progress_monotonic":200.,"last_trusted_progress_kind":"model_response_completed"}
    steps=[{"step":name,"status":"completed","started_monotonic":902.+i,"deadline_monotonic":932.+i,
            "ended_monotonic":902.5+i,"agent_close_failure":None} for i,name in enumerate(("revoke","stop","reap","drain"))]
    life={"steps":steps,"evidence_id":"stop-close","aggregate_started_monotonic":902.,"aggregate_deadline_monotonic":1022.}
    if damage=="incomplete_close":steps[-1]["status"]="operation_failed"
    if damage=="wrong_deadline":stop["absolute_deadline_monotonic"]=1801.
    t={"cleanup_proven":True,"attempts":[{"attempt_id":"attempt"}],"phases":[
        {"stage":"diagnostic","result":"DiagnosticStopped","stop_evidence":stop,"stop_lifecycle":life,"gateway_runtime":wire},
        {"stage":"close","result":"LearningOperationCompleted"}]}
    cell={"status":"timeout","target_pass":None,"regression_pass":None,"cleanup_proven":True}
    got=audit.audit_cell(tmp_path,{},cell,t,{})
    assert got["proof_valid"] is (damage is None),got
    assert not got["verified_quality_pass"] and got["target_pass"] is None and not got["capture_admitted"]


def test_close_audit_rejects_missing_assignment_without_erasing_rows(tmp_path,monkeypatch):
    monkeypatch.setattr(audit,"ROOT",tmp_path/"repo");audit.ROOT.mkdir()
    source="tools/rsi_memory_study/frozen.py";p=audit.ROOT/source;p.parent.mkdir(parents=True);p.write_text("# frozen\n")
    archived=tmp_path/"source-archive"/source;archived.parent.mkdir(parents=True);archived.write_bytes(p.read_bytes())
    rows=runner.assignments();cells=[{**r,"status":"completed"} for r in rows]
    rawsha=write(tmp_path/"cells.json",cells)
    write(tmp_path/"sequence-seal.json",{"config":{"assignments":rows},"source_pins":{source:audit._sha(p.read_bytes())}})
    write(tmp_path/"sequence-closed.json",{"status":"COMPLETED","expected_cells":20,"completed_cells":20,"cells_sha256":rawsha})
    report=[{**r,"sequence_audit":{"proof_valid":True}} for r in rows]
    assert audit.audit_sequence(tmp_path,rows,report)["proof_valid"]
    cells.pop();write(tmp_path/"cells.json",cells)
    got=audit.audit_sequence(tmp_path,rows,report)
    assert not got["proof_valid"] and got["registered_cells"]==20 and got["recorded_cells"]==19
