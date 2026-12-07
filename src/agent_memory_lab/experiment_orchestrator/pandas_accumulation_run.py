"""Source-only common-experience replay with sealed held-out Pandas comparisons."""
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
import argparse
import ast
import difflib
import hashlib
import json
import time
import uuid
from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator.memory_probe_application import _implementation_manifest, _archive_implementation_sources
from agent_memory_lab.experiment_orchestrator.memory_probe_environment import admit_probe_solver_image
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeEpisode, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import ProductionProbeBackend
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task, probe_task_content_sha256
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import project_probe_catalog
from agent_memory_lab.experiment_orchestrator.pandas_goal_control import PandasGoalControl
from agent_memory_lab.experiment_orchestrator.pandas_goal_trace import GoalTraceRecorder
from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import pandas_goal_runtime_profile
from agent_memory_lab.experiment_orchestrator.pandas_goal_resources import resource_runtime_profile, observe_goal_resources
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import astra_medium_runtime_profile
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import SourceEvidence, MemoryCard, BankSnapshot, PublicMemoryQuery, initialize_bank, accumulate
from agent_memory_lab.experiment_orchestrator.pandas_memory_delivery import freeze_selection
from agent_memory_lab.experiment_orchestrator.pandas_memory_writer import build_pandas_writer_bundle, PandasWriterOutputCollector, capture_cards, pandas_writer_catalog
from agent_memory_lab.experiment_orchestrator.pandas_probe_writer_run import run_curator
from agent_memory_lab.experiment_orchestrator.pandas_source_evidence import _declared_symbols
from agent_memory_lab.experiment_orchestrator.pandas_accumulation_eval import ROOT, OUT, SCENARIO, SCENARIO_ROOT, load_task, write_new
UPSTREAM='82fa27153e5b646ecdb78cfc6ecf3e1750443892'
SEED=ROOT/'artifacts/pandas-goal-v1/codex/goal-astra-high-001'
ARMS=('none','fixed','append','maintained')


def ENCODE(text):
    import tiktoken

    return tiktoken.get_encoding('o200k_base').encode(text, disallowed_special=())


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def tokens(text):return len(ENCODE(text))
def read(path):return json.loads(path.read_text())
def plan(*,source_attempts=1):
    return ProbePlan('pandas-accumulation-v2',(ProbeEpisode('sequence',ProbeTask(SCENARIO,'large-test-describe'),ProbeTask(SCENARIO,'large-test-info')),),arms=('none',),
        source_effort='high',reader_effort='high',writer_effort='low',source_max_attempts=source_attempts,
        source_timeout_seconds=1800,reader_timeout_seconds=1800,capture_timeout_seconds=180,evaluation_timeout_seconds=180,total_wall_seconds=1800)

def profile(base):return resource_runtime_profile(pandas_goal_runtime_profile(astra_medium_runtime_profile(base,effort='high'),max_model_requests=300,max_model_wall_seconds=1800))

def init():
    if (OUT/'plan.json').exists():return
    for task in ('large-test-info','large-test-describe'):
        b=read(OUT/'preflight'/task/'result.json');assert not b['target_passed'] and b['snapshot_unchanged']
    orders=[['none','fixed','append','maintained'],['maintained','append','fixed','none']]
    config={'schema':'pandas-common-experience-v2','seed_run':str(SEED.relative_to(ROOT)),'seed_result_sha256':sha(SEED/'result.json'),
        'source_update':'large-test-describe','held_out_probe':'large-test-info','model':'gpt-6-astra','solver_effort':'high','writer_effort':'low',
        'per_cell_total_seconds':1800,'diagnostic_reserve_seconds':480,'max_model_requests':300,'probe_submissions':1,'update_submissions':2,
        'c0_order':['none','fixed'],'c1_orders':orders,'source_updates_shared':True,'probe_writes':False,'retrieval':'R0 immutable public query,task-start,max3cards,1200proxy tokens',
        'baselines':{task:sha(OUT/'preflight'/task/'result.json') for task in ('large-test-info','large-test-describe')},
        'limits':['Two source tasks, one distinct held-out task; repeated probes are not independent tasks.','Known shared missing implementation overlap; related feature reuse, not clean abstract transfer.','No unrelated/counterexample tasks or long-term regression guarantee. Info has no baseline-passing original regression file groups; use all original groups as restoration checks, code regression rate is unidentifiable.','Source and memory construction costs counted separately from reader cost.','Failures remain; no tuning of cards/retriever after probe results.'],
        'writer_failure_policy':'one call per source; preserve invalid/empty output; no silent repair','curator_failure_policy':'engine rejects invalid decisions and preserves originals; infrastructure stops maintenance',
        'timeout_policy':'retain partial code; separately evaluate after cleanup if possible; does not become completed candidate'}
    write_new(OUT/'plan.json',config)
    write_new(OUT/'implementation.json',_implementation_manifest());_archive_implementation_sources(OUT,read(OUT/'implementation.json'))
    # Include this new orchestration and baseline qualifier in the seal.
    write_new(OUT/'orchestration-sha256.json',{str(p.relative_to(ROOT)):sha(p) for p in [Path(__file__).resolve(),Path(__file__).with_name('pandas_accumulation_eval.py').resolve()]})
    query=PublicMemoryQuery.from_description(repo='pandas',upstream_revision=UPSTREAM,description=(SCENARIO_ROOT/'public/coding_tasks/large-test-info.md').read_text())
    write_new(OUT/'query.json',asdict(query))

def verify_seal():
    for rel,h in read(OUT/'orchestration-sha256.json').items():assert sha(ROOT/rel)==h,'orchestration changed after freeze'
    for task,h in read(OUT/'plan.json')['baselines'].items():assert sha(OUT/'preflight'/task/'result.json')==h

def source_evidence(directory,task):
    """Only a safe source's frozen snapshots and public tool projection may enter a writer."""
    r=read(directory/'result.json');t=read(directory/'work/telemetry.json');binding=read(directory/'work/probe-binding.json')
    assert r.get('source_gate_passed') is True and r['cleanup_proven'] is True and t['source'] is True and not t['success_capture']
    assert t['provenance']['coding_task_id']==task and all(a['agent_session_id']==t['session_id'] for a in t['attempts'])
    assert t['provenance']['evaluation_semantic_commitment']==binding['run']['positions'][0]['evaluation_semantic_commitment']
    final=t['attempts'][-1];assert final['target_passed'] and final['regression_passed'] and not final['infrastructure_failure']
    snapshots=directory/'work/private-candidate-snapshots/position-1';entry=snapshots/'task-entry';candidate=snapshots/f"attempt-{len(t['attempts'])}"
    assert candidate_tree_sha256(candidate)==final['candidate_snapshot_sha256']==final['evaluated_snapshot_sha256']
    assert candidate_tree_sha256(entry)==t['attempts'][0]['delta_base_tree_sha256']
    issue=(SCENARIO_ROOT/f'public/coding_tasks/{task}.md').read_text()
    assert (directory/'work/coding-tasks/position-1/materialized-task/coding_task/specification.md').read_text()==issue
    changes=[];symbols=set();paths=[]
    for after in sorted((candidate/'pandas/core').rglob('*.py')):
        relative=after.relative_to(candidate).as_posix();before=entry/relative
        if not before.is_file() or before.read_bytes()==after.read_bytes():continue
        paths.append(relative);symbols.update(_declared_symbols(before.read_text(),relative));symbols.update(_declared_symbols(after.read_text(),relative))
        diff=''.join(difflib.unified_diff(before.read_text().splitlines(True),after.read_text().splitlines(True),fromfile='baseline/'+relative,tofile='successful/'+relative,n=3))
        changes.append({'path':relative,'diff':diff,'before_sha256':sha(before),'after_sha256':sha(after)})
    public=[]
    trace_hashes={}
    for f in sorted((directory/'public-tool-trace').glob('*.public-tools.json')):
        trace_hashes[f.name]=sha(f)
        for item in read(f)['records']:
            if item['event']=='item.completed' and item['kind']=='command_execution':
                cmd=item.get('command','');output=item.get('aggregated_output','')
                cmd=cmd.get('text','') if isinstance(cmd,dict) else cmd;output=output.get('text','') if isinstance(output,dict) else output
                # Keep test summaries and bounded output tails; never infer a causal fix.
                if 'pytest' in cmd or item.get('exit_code') not in (None,0):
                    public.append({'command':cmd[:2000],'exit_code':item.get('exit_code'),'output_tail':output[-3000:],
                        'truncated':len(cmd)>2000 or len(output)>3000,'source_trace':f.name,'source_line':item['source_line']})
    source=SourceEvidence(task,t['attempts'][0]['delta_base_tree_sha256'],final['candidate_snapshot_sha256'],t['session_id'],
        (str((directory/'result.json').relative_to(ROOT)),'sha256:'+sha(directory/'result.json')),True,True)
    evidence={'schema':'pandas-goal-source-only-evidence/v2','source':asdict(source),'source_task_id':task,'public_issue':issue,
        'source_plan_sha256':sha(directory/'plan.json'),'source_result_sha256':sha(directory/'result.json'),'telemetry_sha256':sha(directory/'work/telemetry.json'),
        'production_diff_allowlist':paths,'supported_symbols':sorted(symbols),'production_changes_from_task_entry':changes,
        'public_tool_observations':public[-18:],'public_tool_selection':'last18 matching completed pytest/nonzero commands, bounded tails; omitted records are unknown',
        'trace_hashes':trace_hashes,'limits':['Source-only; no future target/query or probe results.','Do not reproduce the complete patch in memory.','Successful source only; transfer usefulness is unproven.','Tool failure does not prove a causal bug or applicability.']}
    assert len(json.dumps(evidence).encode())<512*1024
    return evidence,source

class Campaign:
    def __init__(self):
        self.image=admit_probe_solver_image(OUT/'admission',lock_path=ROOT/'artifacts/memory-probe-pandas-v1/environment/build-001/solver-image.lock.json')
    def backend(self, *, p=None,goal=None,writer=False):
        return ProductionProbeBackend(p or plan(),solver_image=self.image,profile_transform=profile,success_capture=False,
            scenario_loader=load_probe_task if writer else load_task,catalog_builder=project_probe_catalog,goal_control=goal,diagnostic_idle_seconds=1799)
    def solve(self,identity,task,*,source=False,selection=None):
        directory=OUT/'runs'/identity
        if (directory/'result.json').exists():return read(directory/'result.json')
        directory.mkdir(parents=True,exist_ok=False)
        recorder=GoalTraceRecorder(directory/'public-tool-trace',max_turns=2 if source else 1)
        controller=PandasGoalControl(recorder,max_turns=2 if source else 1,max_seconds=1800,max_requests=300,resource_observer=observe_goal_resources,memory_probe=True)
        p=plan(source_attempts=2 if source else 1);backend=self.backend(p=p,goal=controller)
        scenario=load_task(SCENARIO_ROOT,task)
        config={'identity':identity,'task':task,'source':source,'plan':asdict(p),'projection_sha256':probe_task_content_sha256(scenario),
            'gateway_profile_sha256':backend.profile.profile_content_sha256,'memory_body_sha256':None if selection is None else hashlib.sha256(selection.body.encode()).hexdigest(),
            'memory_body':None if selection is None else selection.body,'parent_plan_sha256':sha(OUT/'plan.json')}
        write_new(directory/'plan.json',config)
        run_id='pandas-acc-'+uuid.uuid4().hex[:16];write_new(directory/'started.json',{'run_id':run_id,'status':'running'})
        start=time.monotonic();outcome=backend.execute(task=ProbeTask(SCENARIO,task),run_id=run_id,source=source,memory=selection,memory_text=None if selection is None else selection.body,work_root=directory/'work')
        d=outcome.diagnostics or {};safe=outcome.status=='completed' and outcome.target_pass is True and outcome.regression_pass is True and d.get('cleanup_proven') is True
        result={'identity':identity,'run_id':run_id,'task':task,'source':source,'status':outcome.status,'failure_reason':outcome.failure_reason,
            'target_pass':outcome.target_pass,'regression_pass':outcome.regression_pass,'cleanup_proven':d.get('cleanup_proven',False),'safe_completion':safe,'source_gate_passed':safe and source,
            'elapsed_seconds':time.monotonic()-start,'goal':d.get('goal'), 'memory_exposure':d.get('exposure_status'),'memory_events':d.get('events'),'memory_written':False}
        write_new(directory/'result.json',result);print(json.dumps({k:v for k,v in result.items() if k not in ('goal','memory_events')}),flush=True)
        if not result['cleanup_proven']:raise RuntimeError('cleanup unproven; halt further cells')
        return result
    def capture(self,identity,directory,task):
        dest=OUT/'writers'/identity
        if (dest/'result.json').exists():return tuple(MemoryCard.from_dict(c) for c in read(dest/'result.json')['cards'])
        dest.mkdir(parents=True,exist_ok=False);evidence,source=source_evidence(directory,task);write_new(dest/'source-evidence.json',evidence)
        bundle=build_pandas_writer_bundle(dest/'bundles',evidence)
        collector=PandasWriterOutputCollector(bundle,admit=lambda payload:capture_cards(payload,source=source,repo='pandas',upstream_revision=UPSTREAM,card_id_prefix=identity,token_count=tokens,allowed_symbols=tuple(evidence['supported_symbols']),allowed_paths=tuple(evidence['production_diff_allowlist'])))
        p=replace(plan(),reader_effort='low',reader_timeout_seconds=180);backend=self.backend(p=p,writer=True)
        backend.scenario_store=bundle.scenario_root.parent;backend.catalog_builder=pandas_writer_catalog
        write_new(dest/'plan.json',{'source_evidence_sha256':sha(dest/'source-evidence.json'),'effort':'low','max_seconds':180,'max_cards':3,'max_card_tokens':250,'future_target_supplied':False})
        rid='pandas-capture-'+uuid.uuid4().hex[:16];start=time.monotonic();out=backend.execute(task=ProbeTask(bundle.scenario_id,bundle.task_id),run_id=rid,source=False,memory=None,memory_text=None,work_root=dest/'work',delivery=collector)
        d=out.diagnostics or {};accepted=out.status=='completed' and out.target_pass is True and out.regression_pass is True and d.get('cleanup_proven') is True and collector.value is not None
        cards=collector.value if accepted else ()
        write_new(dest/'result.json',{'run_id':rid,'accepted':accepted,'status':out.status,'format_pass':out.target_pass,'input_integrity_pass':out.regression_pass,'cleanup_proven':d.get('cleanup_proven'),'elapsed_seconds':time.monotonic()-start,'cards':[c.to_dict() for c in cards],'gateway_runtime':[ph.get('gateway_runtime') for ph in d.get('phases',[]) if ph.get('stage')=='diagnostic']})
        if collector.body is not None:(dest/'writer-output.json').write_text(collector.body)
        if not d.get('cleanup_proven'):raise RuntimeError('writer cleanup unproven')
        return cards
    def checkpoint(self,name,banks,order):
        query=PublicMemoryQuery(**read(OUT/'query.json'));selections={}
        for arm in order:
            selected,audit=freeze_selection(banks[arm],query,tokens)
            f=OUT/'retrieval'/name/(arm+'.json')
            if f.exists():assert read(f)==json.loads(json.dumps(audit))
            else:write_new(f,audit)
            selections[arm]=selected
        for arm in order:self.solve(name+'-'+arm,'large-test-info',selection=selections[arm])
    def run(self):
        seed=self.capture('seed',SEED,'large-test-all-methods')
        if not seed:raise RuntimeError('no usable seed; do not compare empty banks')
        banks={a:initialize_bank(a,seed,tokens) for a in ARMS}
        for a,b in banks.items():
            f=OUT/'banks/c0'/(a+'.json')
            if not f.exists():write_new(f,b.to_dict())
        self.checkpoint('c0',banks,('none','fixed'))
        update=self.solve('common-update','large-test-describe',source=True)
        if not update['source_gate_passed']:raise RuntimeError('update source not safe; accumulation cannot be claimed')
        new=self.capture('update',OUT/'runs/common-update','large-test-describe')
        if not new:raise RuntimeError('no usable update; accumulation cannot be claimed')
        count=[0]
        study=SimpleNamespace(output=OUT,plan=plan(),backend=self.backend(writer=True),encode=ENCODE)
        def curator(request):
            count[0]+=1;identity='curator-'+str(count[0]);f=OUT/'writers'/identity/'result.json'
            if f.exists():
                from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import CuratorDecision
                d=read(f);assert d['accepted'];v=d['decision'];return CuratorDecision(v['action'],tuple(v['card_ids']),None if v['merged_card'] is None else MemoryCard.from_dict(v['merged_card']),v['rationale'])
            return run_curator(study,request,writer_id=identity)
        for arm in ('append','maintained'):
            banks[arm]=accumulate(banks[arm],new,event_id='common-update',token_count=tokens,curator=curator if arm=='maintained' else None)
        for a,b in banks.items():
            f=OUT/'banks/c1'/(a+'.json')
            if not f.exists():write_new(f,b.to_dict())
        for i,order in enumerate(read(OUT/'plan.json')['c1_orders'],1):self.checkpoint('c1-r'+str(i),banks,tuple(order))
        write_new(OUT/'finished.json',{'status':'completed','probe_cells':10,'source_updates':1,'memory_methods':list(ARMS)})

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--init',action='store_true');parser.add_argument('--run',action='store_true');args=parser.parse_args()
    if args.init:init()
    if args.run:verify_seal();Campaign().run()
if __name__=='__main__':main()
