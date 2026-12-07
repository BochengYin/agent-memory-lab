"""Synthetic Matplotlib v3 checkpoint identity and failure-preservation boundary."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import hashlib
from pathlib import Path
import pytest
from tools.rsi_memory_study import codex_continuation_v3 as c
from tools.rsi_memory_study import run_five_repo
from tests.unit.test_rsi_codex_continuation_v2 import write, synthetic_only
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import write_transferable_memory_card
from test_memory_probe_memory_v2 import card

@pytest.fixture
def fixture(tmp_path, monkeypatch):
    root = tmp_path.resolve(); monkeypatch.setattr(c, "ROOT", root); c._CACHE.clear()
    origin = root / c.ORIGIN; origin.mkdir(parents=True)
    raw = b"# public synthetic archived code\n"
    pins = {"src/agent_memory_lab/synthetic.py": hashlib.sha256(raw).hexdigest()}
    archived = origin / "source-archive/src/agent_memory_lab/synthetic.py"
    archived.parent.mkdir(parents=True); archived.write_bytes(raw)
    epoch = c.canonical(pins); monkeypatch.setattr(c, "ORIGIN_EPOCH", epoch); monkeypatch.setattr(c, "SOURCE_COUNT", 1)
    rows = []
    for position in range(1, 11):
        task = {1:"seq-22835",2:"seq-22865"}.get(position, "synthetic-"+str(position))
        for arm in (("none","memory") if position % 2 else ("memory","none")):
            rows.append(dict(cell_id=f"p{position:02}-{arm}-{task}", task_id=task, scenario_id="synthetic-matplotlib",
                position=position, arm=arm, role="source" if arm=="memory" else "target", repetition=1, family="synthetic", dataset="development"))
    config = dict(schema="rsi-memory-v1.codex-multirepo-medium-sequence/v1",repo_spec={"repo_id":"matplotlib"},
        assignments=rows,initial_bank=[],historical_cards_allowed=False,solver_seconds=900,trial_identity="old-trial")
    cells=[]; bank=[]
    for i,row in enumerate(rows[:3]):
        formal=i<2
        proof=dict(proof_valid=formal,formal_evidence_valid=formal,target_pass=True if formal else None,
            regression_pass=True if formal else None,capture_admitted=row["arm"]=="memory" and formal)
        cell={**row,"run_id":"run-"+str(i),"stage":"stage","status":"completed" if formal else "infrastructure_failed",
            "cleanup_proven":True,"target_pass":True if formal else None,"regression_pass":True if formal else None,
            "memory_admitted":row["arm"]=="memory" and formal,"memory_written":row["arm"]=="memory" and formal,"sequence_audit":proof}
        if i==1:
            value=replace(card(),memory_id="own-one",source_task_id=row["task_id"])
            cell["memory_file"]="cards/own.json"; (origin/"cards").mkdir()
            write_transferable_memory_card(origin,cell["memory_file"],value)
            bank.append(dict(memory_id=value.memory_id,sha256=value.content_sha256,source_scenario_id=row["scenario_id"],
                source_task_id=row["task_id"],source_position=1,source_cell_id=row["cell_id"],source_run_id=cell["run_id"],memory_file=cell["memory_file"]))
        cells.append(cell)
        for name in ("work/"+row["cell_id"]+"/telemetry.json","selections/"+row["cell_id"]+".json",
                "workflow-receipts/"+row["cell_id"]+".json","diagnostics/"+row["cell_id"]+".json"):
            write(origin/"stage"/name,{})
    write(origin/"sequence-seal.json",dict(config=config,config_sha256=c.canonical(config),source_pins=pins,source_pins_sha256=epoch))
    write(origin/"cells.json",cells);write(origin/"bank.json",{"entries":bank})
    for name in ("expected-task-semantics.json","scope-extension-manifest.json","codex-task-environment-admission.json"):
        write(origin/name,{})
    plan=root/"artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/continuation-004/queue-plan-002.json"
    write(plan,{"jobs":[{"output":c.ORIGIN,"configuration":config}]})
    write(root/"stop.json",{});write(root/"absence.json",{})
    stop,absence=c._pin(root/"stop.json"),c._pin(root/"absence.json")
    write(root/"proposal.json",{"read_evidence":[stop,absence,c._pin(plan)]})
    auth=dict(schema="rsi-memory-v1.prospective-diagnostic-artifact-isolation-authorization/v1",
        selected_option="validate_prospective_diagnostic_artifact_isolation_then_continue77",implementation_and_validation_authorized=True,
        new_native_execution_authorized_only_after_actual_validated_admission=True,no_started_primary_retry=True,no_old_proof_rebinding=True,
        guard_unchanged=True,old_integrity_rejection_not_reclassified_as_cli=True,both_providers_and_arms_same_policy=True,
        only_remaining_unstarted_primary_authorized=77,must_protect_started_primary=123,
        only_own_codex_matplotlib_prior_memory_restoration_candidate=1,remaining_jobs={"codex_matplotlib_suffix":17},
        implementation_review_shared_seconds=900,postscore_readonly_capture_seconds=90,effort="medium",
        score_or_budget_or_memory_mechanism_change_authorized=False,adopted_proposal=c._pin(root/"proposal.json"))
    write(root/"authorization.json",auth);decision=c._pin(root/"authorization.json");monkeypatch.setattr(c,"AUTHORIZATION",decision)
    adapter=root/"artifacts/rsi-memory-v1/adapter.py";adapter.parent.mkdir(parents=True,exist_ok=True)
    adapter.write_text("import json\ndef replay_prefix(origin_output,*,fresh=True):\n assert fresh is True\n return json.loads((origin_output/'fixture-replay.json').read_bytes())\n")
    ref=c._pin(adapter)
    restored=[{**x,"origin_card":c._pin(origin/x["memory_file"]),"restored_memory_file":"restored-memory/"+x["source_cell_id"]+".json"} for x in bank]
    admission=dict(administrative_admission=True,cli_exception_applied=False,formal_verdict_preserved_null=True,
        reason="preserved_candidate_output_integrity_rejection",actual_native_exit_codes=[0,0],authorization=decision,
        stop_failure=stop,owned_absence=absence,guard_unchanged=True,framework_bug_claimed=False)
    replay=dict(schema=c.REPLAY_SCHEMA,proof_valid=True,issues=[],origin_output=c.ORIGIN,source_epoch_sha256=epoch,
        model_calls=0,guard_denied_attempts={"unselected_scenario_io":0,"process_or_socket":0},historical_dependency_reproduction_complete=False,
        archive_source_count=1,archive_source_pins=pins,source_archive=c.ORIGIN+"/source-archive",
        loaded_archived_modules=[{"module":"agent_memory_lab.synthetic","source":c._pin(archived)}],auxiliary_dependencies=[],
        records=[dict(assignment=row,run_id=cell["run_id"],cleanup_proven=True,proof=cell["sequence_audit"],
            saved_non_source_proof_equal=True if i<2 else None,session_id="session-"+str(i),native_thread_sha256s=[str(i)*64,str(i+3)*64])
            for i,(row,cell) in enumerate(zip(rows,cells))],restored_cards=restored,administrative_unknown_admission=admission,
        adapter_dependencies=[ref],adapter_source=ref,read_evidence=[c._pin(origin/"cells.json")])
    path=origin/"fixture-replay.json";write(path,replay)
    return SimpleNamespace(root=root,origin=origin,config=config,rows=rows,replay=replay,replay_path=path,
        kwargs=dict(decision_ref=decision,stop_ref=stop,absence_ref=absence,replay_adapter_ref=ref))


def test_only_one_owned_card_and_unstarted17_are_restored(fixture):
    f=fixture; doc=c.build_checkpoint(f.origin,**f.kwargs)
    assert len(doc["protected_assignments"])==3 and len(doc["assignments"])==17 and len(doc["restored_cards"])==1
    assert doc["assignments"][0]["cell_id"]=="p02-none-seq-22865"
    assert {arm:sum(x["arm"]==arm for x in doc["assignments"]) for arm in ("memory","none")}=={"memory":8,"none":9}
    cp=c.RestoredCheckpoint({},doc,f.replay)
    applied=c.apply_configuration({**f.config,"trial_identity":"fresh-trial"},cp)
    assert applied["historical_cards_allowed"]==c.HISTORY and applied["restored_checkpoint_v3"]["restored_bank_count"]==1
    assert "restored_checkpoint_v2" not in applied and "restored_checkpoint" not in applied
    assert f.replay["records"][-1]["proof"]["formal_evidence_valid"] is False


@pytest.mark.parametrize("damage",["cli_reclassification","guard_relaxation","formal_rewrite","foreign_card","no_cleanup","source_drift"])
def test_invalid_restore_evidence_fails_closed(fixture,damage):
    f=fixture; value=deepcopy(f.replay)
    if damage=="cli_reclassification":value["administrative_unknown_admission"]["cli_exception_applied"]=True
    elif damage=="guard_relaxation":value["administrative_unknown_admission"]["guard_unchanged"]=False
    elif damage=="formal_rewrite":value["records"][-1]["proof"]["formal_evidence_valid"]=True
    elif damage=="foreign_card":value["restored_cards"][0]["source_run_id"]="foreign-run"
    elif damage=="no_cleanup":value["records"][-1]["cleanup_proven"]=False
    else:(f.origin/"source-archive/src/agent_memory_lab/synthetic.py").write_text("# drift\n")
    write(f.replay_path,value)
    with pytest.raises(ValueError):c.build_checkpoint(f.origin,**f.kwargs)


@pytest.mark.parametrize("provider,repo",[("claude","matplotlib"),("codex","astropy"),("codex","qualification")])
def test_foreign_v3_route_rejects_before_reading_checkpoint(monkeypatch,provider,repo):
    monkeypatch.setattr(run_five_repo,"load_extension",lambda *args:None)
    monkeypatch.setattr(run_five_repo,"repo_spec",lambda *args:SimpleNamespace())
    monkeypatch.setattr(run_five_repo,"qualification_spec",lambda:SimpleNamespace())
    with pytest.raises(ValueError,match="v3 checkpoint"):
        run_five_repo.prepare(provider,repo,"unused","a"*64,continuation_checkpoint_v3="unused",continuation_checkpoint_v3_sha256="b"*64)
