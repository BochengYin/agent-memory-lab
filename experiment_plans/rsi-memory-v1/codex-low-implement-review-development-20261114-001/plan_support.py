"""Finite stdlib plan verification. No project imports or actor launch on import."""
from pathlib import Path
import datetime
import hashlib
import json
import math
import os
import re

ROOT=Path(__file__).resolve().parents[3]
COHORT='codex-low-implement-review-development-20261114-001'
PLAN='experiment_plans/rsi-memory-v1/'+COHORT
CAMPAIGN='artifacts/rsi-memory-v1/'+COHORT
WORKFLOW_ID='codex-low-implement-review-v1'
PROFILE_ID='codex-sol61-low-cli01591'
IMAGE='sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858'
PARAMETERS={'parallel_tool_calls': False, 'reasoning_context': 'all_turns', 'reasoning_effort': 'low', 'verbosity': 'low'}
CLIENT_ID='codex01591-low-none-v1'
SOLVER_LOCK={'path': 'artifacts/rsi-memory-v1/codex01591-client-qualification-20261110-001/build-001/solver-image.lock.json', 'sha256': '9731c0500ffae19fb9b9bfe12f88dd319f236f08b667244c5e507924bc7f6a50'}
COUNTS={'qualification':1,'screen':3,'confirm':5}
DEPENDENCIES={'qualification':(),'screen':('qualification',),'confirm':('qualification','screen')}
SCHEMAS={k:'rsi-memory-v1.codex-low-review-'+v+'/v1' for k,v in {
 'protocol':'protocol','preflight':'stage-preflight','freeze':'code-freeze','launch':'stage-launch',
 'absence':'owned-absence','owner':'audit-owner-ready','audit':'stage-independent-audit',
 'ledger':'first-audit-start','gate':'stage-gate'}.items()}
ROW_FLAGS=('strict_main_cell_proof_pass','native_typed_close_pass','paired_native_workflow_chain_pass',
 'two_role_cli_inference_proven','actual_low4_proven','formal_semantics_proven')
SEMANTIC=('evaluator_id','evaluator_runtime_sha256','evaluator_configuration_sha256','invocation_plan_sha256','authoritative_guard_assets_sha256','evaluation_request_context_sha256')
PREFLIGHT_REFS=('protocol','config','code_freeze','code_inventory','launcher','support','close_reader',
 'closed_metadata','observer','wall_clock_policy','offline_validation','prior_native_window_closure')


def require(value,message):
 if not value:raise ValueError(message)
def hx(v):return type(v) is str and re.fullmatch('[0-9a-f]{64}',v) is not None
def integer(v,lo=0,hi=None):return type(v) is int and v>=lo and (hi is None or v<=hi)
def finite(v):return type(v) in (int,float) and math.isfinite(v)
def obj(v):return v if type(v) is dict else {}
def canonical(v):return hashlib.sha256(json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()
def encoded(v):return json.dumps(v,sort_keys=True,ensure_ascii=False,indent=2,allow_nan=False).encode()+b'\n'
def inside(value,existing=True):
 p=Path(value);p=p if p.is_absolute() else ROOT/p
 require('..' not in p.parts and p.is_relative_to(ROOT),'path escapes repo')
 for q in (p,*p.parents):
  if q==ROOT.parent:break
  require(not q.is_symlink(),'symlink forbidden')
 if existing:require(p.is_file(),'ordinary file missing')
 return p
def sha(p):
 p=inside(p);require(p.stat().st_size<=67108864,'file too large');h=hashlib.sha256()
 with p.open('rb') as f:
  for part in iter(lambda:f.read(1048576),b''):h.update(part)
 return h.hexdigest()
def read(p):
 p=inside(p);require(p.suffix=='.json' and p.stat().st_size<=16777216 and p.name!='capture.json' and not p.name.startswith('card-') and 'memories' not in p.parts,'bounded metadata required')
 def pairs(items):
  out={}
  for k,v in items:require(k not in out,'duplicate metadata key');out[k]=v
  return out
 return json.loads(p.read_bytes(),object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('nonfinite metadata')))
def exact_ref(ref):return type(ref) is dict and set(ref)=={'path','sha256'} and hx(ref.get('sha256'))
def read_ref(ref):
 require(exact_ref(ref),'exact path/SHA reference required');require(sha(ref['path'])==ref['sha256'],'reference changed');p=inside(ref['path']);return read(p) if p.suffix=='.json' else p.read_bytes()
def fsync_directory(path):
 fd=os.open(path,os.O_RDONLY)
 try:os.fsync(fd)
 finally:os.close(fd)
def write_new(path,value):
 p=inside(path,existing=False);raw=value if type(value) is bytes else encoded(value)
 fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
 try:
  with os.fdopen(fd,'wb',closefd=False) as f:f.write(raw);f.flush();os.fsync(fd)
 finally:os.close(fd)
 fsync_directory(p.parent)
 return {'path':str(p.relative_to(ROOT)),'sha256':hashlib.sha256(raw).hexdigest()}
def inventory():
 return {str(p.relative_to(ROOT)):sha(p) for prefix in ('src/agent_memory_lab','tools/rsi_memory_study',PLAN,CAMPAIGN+'/audit-preparation-001') for p in sorted((ROOT/prefix).rglob('*.py')) if p.is_file()}
def roles(phase):return set(('protocol','source_pins','code_freeze','config','preflight','launch','absence','report'))|{p+'_'+kind for p in DEPENDENCIES[phase] for kind in ('gate','audit')}


def verify_config(c,p,phase):
 require(c.get('schema')=='rsi-memory-v1.stage-config/v1' and c.get('profile_id')==PROFILE_ID,'profile/config schema changed')
 require(not any(k in c for k in ('agent_policy','none_prompt_rendering','workflow_context','source_trace','capture_format','capture_strategy','delivery_timing','task_environment','source_package','resume')),'forbidden legacy client/memory/source fields')
 require(c.get('native_client')==CLIENT_ID and c.get('native_client_solver_lock')==SOLVER_LOCK and p.get('native_client_solver_lock')==SOLVER_LOCK,'finite LOW client/77 lock changed')
 require(c.get('agent_workflow')==p['workflow_selection'] and c.get('declared_edges')==p['declared_edges'],'selection/descriptor mismatch')
 require(all(integer(c.get(k),v,v) for k,v in (('source_seconds',900),('reader_seconds',900),('idle_seconds',800),('evaluation_seconds',120),('source_attempts',2))),'fixed parent budget changed')
 require(c.get('stage')==p['stages'][phase] and c.get('output')==CAMPAIGN+'/'+phase+'-001','stage/output changed')
 rows=c.get('cells');require(type(rows) is list and len(rows)==COUNTS[phase] and len({r.get('cell_id') for r in rows})==len(rows),'finite cells changed')
 for i,r in enumerate(rows,1):
  expected=('memory-probe-synthetic-v2','numeric-related-v1','calibration') if phase=='qualification' else ('swe-context-sympy-10','rel-19484','target')
  require((r.get('scenario_id'),r.get('task_id'),r.get('role'))==expected and r.get('arm')=='none' and r.get('repetition')==i and not any(k in r for k in ('memory','memory_control','workflow_context')),'row outside finite NONE scope')


def clock_observation(launch_path,launch,terminal,pre,pins):
 policy=read_ref(pre['wall_clock_policy']);oref=pre['observer']
 require(policy.get('schema')=='rsi-memory-v1.wall-clock-continuity-policy/v1' and policy.get('policy_id')=='wall-monotonic-pairs-v1','wrong clock policy')
 require(launch.get('observer')==oref and pins.get(oref['path'])==oref['sha256']==sha(oref['path']) and pins.get(pre['wall_clock_policy']['path'])==pre['wall_clock_policy']['sha256'],'clock refs not frozen')
 folder=inside(launch_path).parent;reservation=read(folder/'reservation.json')
 require(reservation.get('status')=='RESERVED_NO_RETRY' and reservation.get('cohort_id')==COHORT and reservation.get('phase')==pre['phase'] and launch.get('reservation_sha256')==sha(folder/'reservation.json') and all(reservation.get(k)==launch.get(k) for k in ('preflight','config','source_pins','stage_root',policy['launch_utc_field'],policy['launch_monotonic_field'])),'durable pair mismatch')
 path=inside(folder/'resources.jsonl');require(path.stat().st_size<=16777216,'clock log too large');raw=path.read_bytes();lines=raw.splitlines();require(2<=len(lines)<=4096,'clock samples missing')
 samples=[json.loads(line) for line in lines];fields={'time','monotonic_seconds','terminal_status','terminal_sha256','resources'}
 require(all(type(r) is dict and set(r)==fields and type(r['resources']) is list for r in samples),'clock sample schema')
 def utc(v):
  require(type(v) is str,'UTC string required');t=datetime.datetime.fromisoformat(v.replace('Z','+00:00'));require(t.utcoffset()==datetime.timedelta(0),'UTC offset0 required');return t
 lu=utc(launch[policy['launch_utc_field']]);lm=launch[policy['launch_monotonic_field']];require(finite(lm),'launch monotonic missing')
 times=[utc(r['time']) for r in samples];monos=[r['monotonic_seconds'] for r in samples];require(all(finite(v) for v in monos),'monotonic missing');wall=[(t-lu).total_seconds() for t in times];mono=[v-lm for v in monos];offset=[w-m for w,m in zip(wall,mono)]
 require(all(v>=0 for v in wall+mono) and all(b>a for a,b in zip(times,times[1:])) and all(b>a for a,b in zip(monos,monos[1:])),'clock sequence')
 require(len(samples)>=policy['minimum_observer_samples'] and max(abs(v) for v in offset)<=policy['max_utc_monotonic_offset_drift_seconds'] and wall[0]<=policy['max_launch_to_first_observer_sample_seconds'],'clock continuity')
 elapsed=terminal.get('elapsed_seconds');require(finite(elapsed),'terminal elapsed missing');coverage=mono[-1]-elapsed
 require(samples[-1]['terminal_status']==terminal.get('status') and terminal.get('status') in ('finished','stopped') and samples[-1]['terminal_sha256']==sha(inside(Path(launch['stage_root'])/'terminal.json')) and policy['minimum_final_monotonic_minus_terminal_elapsed_seconds']<=coverage<=policy['max_launch_to_final_monotonic_minus_terminal_elapsed_seconds'],'clock terminal coverage')
 return {'schema':'rsi-memory-v1.wall-clock-continuity-observation/v1','status':'verified','scope':'owned_observer_UTC_monotonic_continuity_not_provider_timing','observer':oref,'policy':pre['wall_clock_policy'],'resources_sha256':hashlib.sha256(raw).hexdigest(),'sample_count':len(samples),'launch_to_first_wall_seconds':wall[0],'launch_to_last_wall_seconds':wall[-1],'launch_to_last_monotonic_seconds':mono[-1],'max_absolute_clock_offset_seconds':max(abs(v) for v in offset),'final_monotonic_minus_terminal_elapsed_seconds':coverage}


def audit_counts(rows,n):
 require(type(rows) is list and len(rows)==n and all(type(r) is dict for r in rows),'audit rows missing')
 return {'planned':n,'actual_started':sum(r.get('started') is True for r in rows),'valid_quality_results':sum(r.get('valid_quality_result') is True for r in rows),'infra_invalid':sum(r.get('classification')=='infra_invalid' for r in rows),'unknown':sum(r.get('classification')=='unknown' or r.get('started') is None for r in rows),'unstarted':sum(r.get('started') is False for r in rows),'target_passes':sum(r.get('target_pass') is True for r in rows),'regression_passes':sum(r.get('regression_pass') is True for r in rows),'cleanup_passes':sum(r.get('cleanup_proven') is True for r in rows),'mechanism_complete_count':sum(r.get('mechanism_complete') is True for r in rows)}


def verify_gate(ref,phase,pre,p,pins):
 g=read_ref(ref);a=read_ref(g['independent_audit']);ledger=read_ref(g['independent_audit_start']);ready=read_ref(g['owner_ready']);closed=obj(a.get('closed_files'));rows=a.get('cells');n=COUNTS[phase];counts=audit_counts(rows,n)
 require(g.get('schema')==SCHEMAS['gate'] and g.get('cohort_id')==COHORT and g.get('phase')==phase and g.get('closed') is True,'prior gate identity')
 require(a.get('schema')==SCHEMAS['audit'] and a.get('cohort_id')==COHORT and a.get('phase')==phase and a.get('status')=='PASS' and a.get('issues')==[] and a.get('accepted') is True,'prior FIRST not accepted')
 require(a.get('audit_source_sha256')==pins.get(CAMPAIGN+'/audit-preparation-001/audit_closed.py') and a.get('expected_metadata_sha256')==pins.get(CAMPAIGN+'/audit-preparation-001/expected-metadata.json'),'prior auditor not current frozen bytes')
 require(ledger.get('schema')==SCHEMAS['ledger'] and ledger.get('phase')==phase and ledger.get('cohort_id')==COHORT and ledger.get('closed_files')==closed==ready.get('closed_files') and ledger.get('owner_ready_sha256')==a.get('owner_ready_sha256')==g['owner_ready']['sha256'] and set(closed)==roles(phase) and ready.get('schema')==SCHEMAS['owner'] and ready.get('ready') is ready.get('owner_whole_terminal_and_owned_absence_confirmed') is True,'FIRST ledger/authorization mismatch')
 require(closed.get('protocol')==pre['protocol'] and closed.get('source_pins')=={k:pre['source_pins'][k] for k in ('path','sha256')} and closed.get('config')==p['configs'][phase] and a.get('source_pins_sha256')==pre['source_pins']['sha256'],'prior source/config different')
 for key,role,field in (('strict_report','report','strict_report_sha256'),('launch','launch','launch_sha256'),('absence','absence','absence_sha256')):
  require(g.get(key)==closed.get(role) and a.get(field)==g[key]['sha256'],'prior raw reference mismatch')
 for k,v in counts.items():require(integer(a.get(k),v,v) and integer(g.get(k),v,v),'audit/gate integer count mismatch')
 require(all(counts[k]==n for k in ('actual_started','valid_quality_results','target_passes','regression_passes','cleanup_passes','mechanism_complete_count')) and all(counts[k]==0 for k in ('infra_invalid','unknown','unstarted')) and g.get('accepted') is True,'prior unsafe/incomplete')
 require(type(a.get('checks')) is dict and bool(a['checks']) and all(v is True for v in a['checks'].values()),'prior global checks failed')
 config=read_ref(p['configs'][phase]);report=read_ref(closed['report']);launch=read_ref(closed['launch']);absence=read_ref(closed['absence']);raw=read(config['output']+'/cells.json');terminal=read(config['output']+'/terminal.json');records=report.get('records',[])
 require(terminal.get('status')==report.get('terminal_status')=='finished' and report.get('issues')==[] and integer(report.get('assigned_count'),n,n) and len(raw)==len(records)==n and {r.get('cell_id'):r.get('run_id') for r in rows}=={r.get('cell_id'):r.get('run_id') for r in raw}=={r.get('cell_id'):r.get('runtime_run_id') for r in records},'prior raw rows differ')
 require(launch.get('cohort_id')==absence.get('cohort_id')==COHORT and launch.get('phase')==absence.get('phase')==phase and launch.get('config')==p['configs'][phase] and launch.get('source_pins')==pre['source_pins'] and absence.get('launch')==closed['launch'] and absence.get('all_owned_absent') is absence.get('source_pins_unchanged') is True and absence.get('terminal_sha256')==sha(config['output']+'/terminal.json') and absence.get('cells_sha256')==sha(config['output']+'/cells.json'),'prior owned closure differs')
 clock=obj(a.get('wall_clock_observation'));require(clock.get('status')=='verified' and clock.get('observer')==pre['observer'] and clock.get('policy')==pre['wall_clock_policy'] and clock.get('resources_sha256')==a.get('resources_sha256')==sha(inside(closed['launch']['path']).parent/'resources.jsonl'),'prior clock missing')
 bench=p['benchmarks']['qualification' if phase=='qualification' else 'original'];rmap={r['cell_id']:r for r in records};rawmap={r['cell_id']:r for r in raw}
 for row in rows:
  require(row.get('valid_quality_result') is row.get('target_pass') is row.get('regression_pass') is row.get('cleanup_proven') is row.get('mechanism_complete') is True and all(row.get(k) is True for k in ROW_FLAGS) and type(row.get('checks')) is dict and bool(row['checks']) and all(v is True for v in row['checks'].values()),'prior row proof incomplete')
  require(row.get('model')=='gpt-6.1-sol' and canonical(row.get('parameters'))==canonical(PARAMETERS) and integer(row.get('native_process_count'),2,2) and integer(row.get('actual_phase_process_count'),2,2) and len(row.get('child_session_ids',[]))==len(set(row['child_session_ids']))==2 and len(row.get('native_thread_sha256s',[]))==len(set(row['native_thread_sha256s']))==2 and all(hx(h) for h in row['native_thread_sha256s']),'prior actual LOW/two-role identity')
  sem=obj(row.get('evaluation_semantic_commitment'));require(set(sem)==set(SEMANTIC) and all(sem.get(k)==v for k,v in bench['fixed_evaluation_semantic_commitment'].items()) and hx(sem.get('evaluation_request_context_sha256')) and row.get('projection_sha256')==bench['projection_sha256'] and row.get('catalog_sha256')==bench['catalog_sha256'] and row.get('source_revision')==bench['source_revision'],'prior fixed benchmark changed')
  record=rmap[row['cell_id']];actual=rawmap[row['cell_id']];chain=obj(record.get('codex_low_review_workflow_chain'))
  require(record.get('safe_success')=='pass' and obj(record.get('evidence')).get('validity')=='valid' and actual.get('target_pass') is actual.get('regression_pass') is actual.get('cleanup_proven') is True and chain.get('schema')=='rsi-memory-v1.codex-low-review-workflow-proof/v1' and chain.get('status')=='verified' and chain.get('evidence_issues')==[] and chain.get('mechanism_complete') is True and chain.get('workflow_id')==WORKFLOW_ID and chain.get('run_id')==row['run_id'] and chain.get('actual_model_id')==row['model'] and canonical(chain.get('actual_parameters'))==canonical(PARAMETERS) and chain.get('native_process_count')==chain.get('actual_phase_process_count')==2 and chain.get('child_session_ids')==row['child_session_ids'] and chain.get('native_thread_sha256s')==row['native_thread_sha256s'],'prior strict report new chain differs')
 return a


def verify_prior_release(pre,p,pins):
 cl=read_ref(pre['prior_native_window_closure']);prior=p['prior_native_window_identity'];require(pre['prior_native_window_closure']==p['prior_native_window_closure'] and cl.get('cohort_id')==prior['cohort_id'] and str(cl.get('status','')).startswith('CLOSED') and cl.get('closed') is cl.get('all_owned_absent') is cl.get('source_pins_unchanged') is True,'prior window not released')
 old=prior['source_pins'];require(cl.get('source_pins')==old and cl.get('source_pin_count')==old['pin_count'],'prior source identity');oldmap=read_ref({k:old[k] for k in ('path','sha256')});require(len(oldmap)==old['pin_count'] and canonical(oldmap)==old['canonical_sha256'],'prior source identity differs')


def verify(ref,reserved=False,require_new_output=True):
 pre=read_ref(ref);phase=pre.get('phase');require(phase in COUNTS and pre.get('schema')==SCHEMAS['preflight'] and pre.get('status')=='FROZEN_READY' and pre.get('cohort_id')==COHORT,'preflight identity')
 for key in PREFLIGHT_REFS:read_ref(pre[key])
 p=read_ref(pre['protocol']);require(p.get('schema')==SCHEMAS['protocol'] and p.get('cohort_id')==COHORT and p.get('phase_counts')==COUNTS and p.get('historical_results_pooled') is p.get('held_out_admitted') is p.get('source_or_writer_admitted') is p.get('old_qualification_inherited') is False,'protocol changed')
 sel=p['workflow_selection'];desc=p['workflow_descriptor'];require(set(sel)=={'workflow_id','sha256'} and sel['workflow_id']==WORKFLOW_ID and hx(sel['sha256']) and desc.get('workflow_id')==WORKFLOW_ID and desc.get('sha256')==sel['sha256']==canonical({k:v for k,v in desc.items() if k!='sha256'}),'workflow selection/descriptor invalid')
 require(pre.get('workflow_selection')==sel and p.get('profile_id')==PROFILE_ID and p.get('image_content_id')==IMAGE and canonical(p.get('actual_parameters'))==canonical(PARAMETERS),'actual finite workflow contract')
 require(pre['offline_validation']==p['offline_validation'],'offline validation ref differs from registered actual result');validation=read_ref(pre['offline_validation']);require(validation.get('status')=='PASS' and validation.get('returncode')==0 and validation.get('source_files_unchanged') is validation.get('clock_continuous') is True and validation.get('native_provider_started') is False,'offline validation is not actual closed PASS')
 require(pre.get('config')==pre['stage_configs'][phase]==p['configs'][phase] and pre.get('stage_configs')==p['configs'],'config refs mismatch');c=read_ref(pre['config']);verify_config(c,p,phase)
 source=pre['source_pins'];require(type(source) is dict and set(source)=={'path','sha256','canonical_sha256','pin_count'} and hx(source.get('sha256')) and hx(source.get('canonical_sha256')) and integer(source.get('pin_count'),1),'source pins contract');pins=read_ref({k:source[k] for k in ('path','sha256')});require(len(pins)==source['pin_count'] and canonical(pins)==source['canonical_sha256'] and all(hx(h) and sha(path)==h for path,h in pins.items()),'frozen source changed')
 require(all(name==r.get('path') and pins.get(name)==r.get('sha256') for name,r in p['component_source_refs'].items()),'actual bound component sources changed')
 freeze=read_ref(pre['code_freeze']);require(freeze.get('schema')==SCHEMAS['freeze'] and freeze.get('status')=='FROZEN' and freeze.get('cohort_id')==COHORT and freeze.get('source_pins')==source and freeze.get('code_inventory')==pre['code_inventory'] and freeze.get('implementation_manifest')==pre['implementation_manifest'],'code freeze mismatch')
 require(read_ref(pre['code_inventory'])==inventory() and all(pins.get(path)==h for path,h in inventory().items()),'code inventory incomplete')
 impl=pre['implementation_manifest'];mods=obj(impl.get('files'));critical={'experiment_orchestrator/memory_probe_codex_low_review_workflow.py','experiment_orchestrator/memory_probe_codex01591_low.py','experiment_orchestrator/memory_probe_agent_policy.py','implementations/agents/codex/learning_declared_gateway.py','implementations/execution/docker.py','implementations/execution/production_docker.py'}
 require(impl.get('schema_version')=='memory-probe-local-implementation-v1' and impl.get('source_archive')=='implementation-source' and critical.issubset(mods) and all(pins.get('src/agent_memory_lab/'+path)==h for path,h in mods.items()),'actual implementation archive incomplete')
 for key in PREFLIGHT_REFS:
  r=pre[key];require(pins.get(r['path'])==r['sha256'] or key=='code_freeze','required ref not source-pinned')
 require(pre['support']=={'path':PLAN+'/plan_support.py','sha256':sha(PLAN+'/plan_support.py')} and pre['launcher']=={'path':PLAN+'/campaign_stage.py','sha256':sha(PLAN+'/campaign_stage.py')} and pre['close_reader']=={'path':PLAN+'/close_stage.py','sha256':sha(PLAN+'/close_stage.py')} and pre['closed_metadata']=={'path':PLAN+'/closed_metadata.py','sha256':sha(PLAN+'/closed_metadata.py')},'helper identity changed')
 required=p['audit_contract']['preparation_names'];ap=pre.get('audit_preparation_pins');require(type(ap) is dict and set(ap)=={CAMPAIGN+'/audit-preparation-001/'+name for name in required} and all(pins.get(path)==h==sha(path) for path,h in ap.items()),'auditor not frozen')
 require(pre['observer']==p['clock_observer'] and pre['wall_clock_policy']==p['wall_clock_policy'],'clock refs changed')
 verify_prior_release(pre,p,pins)
 require(set(pre.get('prerequisites',{}))==set(DEPENDENCIES[phase]),'prior phase gates missing')
 for dep in DEPENDENCIES[phase]:verify_gate(pre['prerequisites'][dep],dep,pre,p,pins)
 output=inside(c['output'],existing=False);record_dir=inside(CAMPAIGN+'/launch-records/'+phase+'-001',existing=False)
 if reserved:
  require(record_dir.is_dir() and (record_dir/'reservation.json').is_file(),'reservation missing')
 else:require(not record_dir.exists(),'finite launch was already reserved')
 if require_new_output:require(not output.exists(),'finite output exists; no reuse')
 return pre,c,output,record_dir
