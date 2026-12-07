"""Fake serial parent ownership; missing overlays never reserve or launch."""
from pathlib import Path
import json
import pytest
from tools.rsi_memory_study import run_multirepo_codex_suite as s,run_multirepo_suite as shared,run_multirepo_codex as runner,codex_multirepo_images as images
from tools.rsi_memory_study.multirepo_inventory import repo_spec
from test_rsi_multirepo_codex_runner import binding

STAGING=Path(__file__).resolve().parents[2]
for module in (s,shared,runner,images):assert Path(module.__file__).is_relative_to(STAGING)


def write(path,value):path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value))


def fixture(tmp_path,monkeypatch):
    monkeypatch.setattr(s,'ROOT',tmp_path);monkeypatch.setattr(shared,'ROOT',tmp_path);monkeypatch.setattr(runner,'ROOT',tmp_path)
    monkeypatch.setattr(runner,'require_binding',lambda value,spec:value)
    campaign=tmp_path/s.CAMPAIGN_PATH;campaign.mkdir(parents=True)
    source=tmp_path/'src/fake.py';source.parent.mkdir();source.write_text('FROZEN=True\n');pins={'src/fake.py':s._sha(source)}
    monkeypatch.setattr(s,'_current_pins',lambda:dict(pins));bindings={repo:binding(repo_spec(repo))for repo in s.QUEUE}
    # Distinct fake lock paths preserve per-repo argument identity.
    from dataclasses import replace
    bindings={repo:replace(value,solver_lock_path='fake-'+repo+'.lock.json')for repo,value in bindings.items()}
    monkeypatch.setattr(s,'_bindings',lambda paths:bindings)
    monkeypatch.setattr(images,'read_image_binding',lambda path,**kw:next(value for value in bindings.values()if Path(path).name==value.solver_lock_path))
    q=campaign/'qualification-001/sequence-independent-audit.json';write(q,{'fake':True})
    qrefs={'audit':s._ref(q)};monkeypatch.setattr(s,'_qualification',lambda *args:qrefs)
    inventory=lambda spec:{'repo_spec':spec.metadata(),'public_tasks':{task:'public'for task in spec.task_ids}}
    monkeypatch.setattr(s,'verify_repo_files',inventory)
    preflights={}
    for repo,value in bindings.items():
        spec=repo_spec(repo);folder=campaign/'environment-preflight-001'/repo;tasks=[]
        for task in spec.task_ids:
            baseline=folder/task/'result.json';smoke=folder/task/'smoke.json'
            write(baseline,{'status':'completed','owned_cleanup_proven':True})
            write(smoke,{'cleanup_proven':True,'exit_code':0,'result':{'ok':True},'agent_image_content_id':value.image_content_id})
            tasks.append({'task_id':task,'ready':True,'initial_target':'fail','initial_regression':'pass','baseline_result':s._ref(baseline),'solver_smoke':s._ref(smoke)})
        write(folder/'inventory.json',inventory(spec));write(folder/'results.json',{'repo_spec':spec.metadata(),'codex_image_binding':value.metadata(),'tasks':tasks})
        write(folder/'closure.json',{'schema':'rsi-memory-v1.codex-multirepo-environment-preflight/v1','status':'READY','repo':repo,
            'planned_tasks':len(tasks),'checked_tasks':len(tasks),'provider_called':False,'reference_loaded':False,
            'results_sha256':s._sha(folder/'results.json'),'inventory_sha256':s._sha(folder/'inventory.json'),'codex_image_binding_sha256':s._canonical(value.metadata())})
        preflights[repo]=folder/'closure.json'
    monkeypatch.setattr(s,'_replay',lambda output,spec:s._read(output/'sequence-independent-audit.json'))
    return campaign,q,pins,bindings,preflights


def metadata(output,item,plan,*,valid=True):
    rows=[{**row,'status':'completed','target_pass':True,'regression_pass':row['arm']=='none','formal_evidence_valid':True,'sequence_audit':{'proof_valid':True}}for row in item['configuration']['assignments']]
    write(output/'sequence-independent-audit.json',{'schema':'rsi-memory-v1.codex-multirepo-sequence-close-proof/v1','proof_valid':valid,'issues':[]if valid else['fake'],'repo_spec':item['repo_spec'],'registered_cells':len(rows),'recorded_cells':len(rows)})
    write(output/'sequence-seal.json',{'config':item['configuration'],'source_pins':plan['source_pins'],'native_qualification':plan['qualification']['audit'],'environment_preflight':item['environment']['closure']})
    write(output/'sequence-report.json',{'closed':True,'repo_spec':item['repo_spec'],'rows':rows})
    write(output/'sequence-closed.json',{'status':'COMPLETED','source_pins_unchanged':True})


class Process:
    def __init__(self,pid,code):self.pid,self.code,self.n,self.done=pid,code,0,False
    def poll(self):
        self.n+=1
        if self.n<3:return None
        self.done=True;return self.code
    def terminate(self):raise AssertionError('no killing owned child')
    def kill(self):raise AssertionError('no killing owned child')


class Factory:
    def __init__(self,campaign,*,fail=None,invalid=None):self.campaign,self.fail,self.invalid=campaign,fail,invalid;self.calls=[];self.processes=[]
    def __call__(self,args,**kwargs):
        assert all(p.done for p in self.processes),'one OAuth owner at a time'
        repo=args[4];output=Path(args[5]);self.calls.append(repo)
        assert args[3]=='tools.rsi_memory_study.run_multirepo_codex' and args[-1]=='--run' and '--image-binding-lock'in args
        assert kwargs['start_new_session'] is True
        plan=s._read(self.campaign/'campaign-plan.json');item=next(item for item in plan['repositories']if item['repo_id']==repo)
        metadata(output,item,plan,valid=repo!=self.invalid)
        process=Process(4000+len(self.calls),1 if repo==self.fail else 0);self.processes.append(process);return process


def test_preview62_complete_plan_zero_reservations(tmp_path,monkeypatch):
    campaign,q,pins,bindings,preflights=fixture(tmp_path,monkeypatch)
    before=set(tmp_path.rglob('*'))
    plan=s.build_plan(campaign,q,image_bindings={repo:value.solver_lock_path for repo,value in bindings.items()},environment_preflights=preflights)
    assert set(tmp_path.rglob('*'))==before and plan['registered_cells']==62 and plan['queue']==list(s.QUEUE)
    assert all(item['configuration']['initial_bank']==[]for item in plan['repositories'])


@pytest.mark.parametrize('failure,invalid',[(None,None),('pandas',None),(None,'sympy')])
def test_serial_full_or_stop_new_queue_on_infrastructure(tmp_path,monkeypatch,failure,invalid):
    campaign,q,pins,bindings,preflights=fixture(tmp_path,monkeypatch);factory=Factory(campaign,fail=failure,invalid=invalid)
    result=s.run_campaign(campaign,q,image_bindings={repo:value.solver_lock_path for repo,value in bindings.items()},environment_preflights=preflights,popen=factory,sleep=lambda _:None)
    assert result['all_owned_children_exited'] is True and all(p.done for p in factory.processes)
    if failure or invalid:
        stop=failure or invalid;assert factory.calls==list(s.QUEUE[:s.QUEUE.index(stop)+1]) and result['status']=='INCOMPLETE'
    else:
        assert factory.calls==list(s.QUEUE) and result['status']=='COMPLETED'
        assert result['micro31_per_arm']['memory']['target_pass']==31 and result['micro31_per_arm']['memory']['regression_fail']==31


def test_missing_fresh_codex_preflight_rejected_before_parent_reservation(tmp_path,monkeypatch):
    campaign,q,pins,bindings,preflights=fixture(tmp_path,monkeypatch);preflights.pop('pandas')
    with pytest.raises(ValueError):s.build_plan(campaign,q,image_bindings={},environment_preflights=preflights)
    assert not (campaign/'campaign-plan.json').exists() and not (campaign/'runs').exists()


def test_claude_preflight_schema_cannot_qualify_codex(tmp_path,monkeypatch):
    campaign,q,pins,bindings,preflights=fixture(tmp_path,monkeypatch);path=preflights['pandas'];value=json.loads(path.read_text());value.pop('schema');write(path,value)
    with pytest.raises(ValueError):s.build_plan(campaign,q,image_bindings={},environment_preflights=preflights)
    assert not (campaign/'campaign-plan.json').exists()


def test_actual_missing_binding_material_never_spawns_or_reserves(tmp_path,monkeypatch):
    monkeypatch.setattr(s,'ROOT',tmp_path);monkeypatch.setattr(shared,'ROOT',tmp_path)
    campaign=tmp_path/s.CAMPAIGN_PATH;campaign.mkdir(parents=True)
    with pytest.raises(ValueError):s.run_campaign(campaign,None,image_bindings={repo:'pending.lock.json'for repo in s.QUEUE},environment_preflights={},popen=lambda *a,**k:pytest.fail('must not spawn'))
    assert list(campaign.iterdir())==[]
