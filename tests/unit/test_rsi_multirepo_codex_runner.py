"""Codex-only finite plans, qualified-image gates and T/R-independent accounting."""
from dataclasses import dataclass
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import agent_memory_lab
from tools.rsi_memory_study import run_multirepo_codex as r, multirepo_codex_audit as a, multirepo_inventory as inventory
from tools.rsi_memory_study.codex_multirepo_images import CodexImageBinding
from agent_memory_lab.experiment_orchestrator import memory_probe_study_run

STAGING=Path(__file__).resolve().parents[2]
for module in (agent_memory_lab,r,a,memory_probe_study_run): assert Path(module.__file__).is_relative_to(STAGING)


def binding(spec):
    return CodexImageBinding('sympy' if spec.qualification else spec.repo_id,'sha256:'+'e'*64,
        'fake-overlay.lock.json','f'*64,spec.image_content_id,spec.solver_lock_sha256,'build.json','a'*64,'qual.json','b'*64,STAGING)


def test_all31_positions_fresh_empty_banks_and_codex_medium_same_budgets(monkeypatch):
    monkeypatch.setattr(r,'require_binding',lambda value,spec:value)
    allrows=[]
    for repo in inventory.REPO_IDS:
        spec=inventory.repo_spec(repo);config=r.configuration(spec,binding(spec));rows=config['assignments'];allrows+=rows
        assert config['native_client_id']=='codex01591-medium-sequence-v1'
        assert config['source_effort']==config['reader_effort']==config['writer_effort']=='medium'
        assert config['initial_bank']==[] and config['historical_cards_allowed'] is False
        assert (config['solver_seconds'],config['capture_seconds_separate'],config['evaluation_seconds'],config['formal_attempts'],config['max_requests_per_phase'],config['max_concurrency'])==(900,90,180,1,300,4)
        for arm in ('none','memory'):assert [x['task_id']for x in rows if x['arm']==arm]==list(spec.task_ids)
        assert config['repo_spec']==spec.metadata() and config['codex_image_binding']['image_content_id']!=spec.image_content_id
        if repo=='xarray':assert config['task_environment']['sha256']==spec.task_environment_manifest_sha256 and config['codex_environment_mode']=='qualified_codex_agent_overlay_original_fixed_parent_formal_image'
    assert len(allrows)==62 and len({(row['scenario_id'],row['cell_id'])for row in allrows})==62


def test_unqualified_binding_rejected_before_output_or_runtime(tmp_path):
    output=tmp_path/'not-reserved'
    with pytest.raises(ValueError):r.run(output,inventory.repo_spec('pandas'),image_binding=None)
    assert not output.exists()


def test_target_true_regression_false_and_capture_timeout_keep_credit():
    formal={'target_success':True,'target_pass':True,'regression_pass':False,'formal_evidence_valid':True,'joint_success':False,
        'status':'timeout','memory_admitted':False,'sequence_audit':{'capture_budget_stop_proven':True}}
    solver={'target_success':False,'target_pass':None,'regression_pass':None,'formal_evidence_valid':False,'status':'timeout','sequence_audit':{'proof_valid':True,'budget_stop_proven':True,'budget_stop_kind':'wall_timeout'}}
    result=r.summarize([formal,solver])
    assert (result['planned'],result['target_pass'],result['target_unknown'],result['regression_fail'],result['joint_pass'])==(2,1,1,1,0)
    assert result['solver_timeouts']==result['capture_timeouts']==1 and result['target_completion_rate_assigned']==.5


def write(path,value):path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value))


def qfixture(tmp_path,monkeypatch):
    monkeypatch.setattr(r,'ROOT',tmp_path)
    q=tmp_path/'artifacts/rsi-memory-v1/new/qualification-001';proof=q/'sequence-independent-audit.json';pins={'src/fake.py':'a'*64}
    config={'agent_workflow':{'workflow_id':'codex-medium-multirepo-sequence-v1'},'assignments':r.assignments(inventory.qualification_spec())}
    write(proof,{'schema':'rsi-memory-v1.codex-multirepo-sequence-close-proof/v1','proof_valid':True})
    write(q/'sequence-seal.json',{'config':{'repo_spec':inventory.qualification_spec().metadata(),'native_client_id':r.CLIENT_ID,**config},'source_pins':pins})
    rows=[{'cell_id':'qualification-memory','joint_success':True,'memory_admitted':True},
        {'cell_id':'qualification-read','joint_success':True,'selected':[{'memory_id':'source'}],'sequence_audit':{'delivery_proven':True}},
        {'cell_id':'qualification-none','joint_success':True,'selected':[]}]
    write(q/'sequence-report.json',{'rows':rows})
    monkeypatch.setattr(a,'audit_sequence',lambda *args:{'proof_valid':True})
    return proof,config,pins,rows


@pytest.mark.parametrize('damage',[None,'legacy','uncaptured','undelivered','control_leak','wrongepoch'])
def test_qualification_must_be_new_codex_actual_capture_delivery_and_none(tmp_path,monkeypatch,damage):
    proof,config,pins,rows=qfixture(tmp_path,monkeypatch)
    if damage=='legacy':write(proof,{'schema':'rsi-memory-v1.multirepo-sequence-close-proof/v1','proof_valid':True})
    if damage=='uncaptured':rows[0]['memory_admitted']=False
    if damage=='undelivered':rows[1]['sequence_audit']['delivery_proven']=False
    if damage=='control_leak':rows[2]['selected']=[{'memory_id':'source'}]
    if damage=='wrongepoch':pins={'src/fake.py':'b'*64}
    write(proof.parent/'sequence-report.json',{'rows':rows})
    if damage is None:assert r.require_qualification(proof,config,pins)['path'].endswith('sequence-independent-audit.json')
    else:
        with pytest.raises(ValueError):r.require_qualification(proof,config,pins)


@dataclass
class FakePlan:
    source_effort:str='low'
    writer_effort:str='low'
    total_wall_seconds:int=1


def test_study_uses_explicit_codex_client_overlay_and_medium_capture_no_actor(tmp_path,monkeypatch):
    calls=[]
    class Study:
        def __init__(self,output,**kwargs):
            calls.append(kwargs);self.plan=FakePlan();self.backend=SimpleNamespace(plan=None)
    monkeypatch.setattr(memory_probe_study_run,'Study',Study);monkeypatch.setattr(r,'require_binding',lambda value,spec:value)
    spec=inventory.repo_spec('sympy');study,closed=r.make_study(tmp_path/'new',spec,{},binding(spec))
    k=calls[0]
    assert (k['source_seconds'],k['reader_seconds'],k['source_attempts'],k['evaluation_seconds'])==(900,900,1,180)
    assert k['agent_id']=='codex' and k['native_client_id']==r.CLIENT_ID and k['success_capture'] is True
    assert k['capture_format']=='transferable-lesson-v2' and study.plan.source_effort==study.plan.writer_effort=='medium'
    assert study.backend.diagnostic_idle_seconds==800 and closed() is None and not (tmp_path/'new').exists()


def test_all_loaded_project_modules_stay_inside_private_staging():
    import sys
    for name,module in tuple(sys.modules.items()):
        if name=='agent_memory_lab' or name.startswith(('agent_memory_lab.','tools.rsi_memory_study.','tools.production_runtime_image.')):
            path=getattr(module,'__file__',None)
            if path is not None:assert Path(path).is_relative_to(STAGING),(name,path)
