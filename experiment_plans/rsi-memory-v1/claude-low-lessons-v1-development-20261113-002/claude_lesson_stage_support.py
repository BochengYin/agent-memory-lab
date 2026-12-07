"""Stdlib-only frozen launcher guards; no project import or actor admission."""
from pathlib import Path
import ast
import hashlib
import json
import os
import re

ROOT=Path(__file__).resolve().parents[3]
COHORT='claude-low-lessons-development-20261113-002'
CAMPAIGN='artifacts/rsi-memory-v1/claude-low-lessons-v1-development-20261113-002'
PLAN='experiment_plans/rsi-memory-v1/claude-low-lessons-v1-development-20261113-002'
CLIENT='claude2185-lessons-v1'
PROFILE='claude-sonnet5-low-lessons-v1'
PROTOCOL_SHA='0d221726cf6c9bc36210283400b9cca8d8fca418d543211b44f6d1999eef3d12'
CONFIG_SHA={'qualification':'1450a90696a5e72371e3b8c86d4fa8e1cd2af0f0008ce9147faadc2f3265b6c3','development':'f3cce0fe979274dac7a57a2dc4f968cae49e7c75d13d67090048d19102fb5c25','confirm':'13e8680a334700ebd3324e77630fb887bf272eb12acce111a73a311531f8e2e6'}
COUNTS={'qualification':3,'development':6,'confirm':5}
STAGES={'qualification':'stage2-claude-low-lessons-public-002','development':'stage2-claude-low-lessons-development-002','confirm':'stage2-claude-low-lessons-confirm-002'}
PARAMS={'effort':'low','max_tokens':32000,'thinking_type':'adaptive'}
IMAGE='sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41'
LOCK={'path':'artifacts/rsi-memory-v1/solver-calibration-20261108-v4-claude-medium-budget900/sonnet5-medium-screen-001/solver-image.lock.json','sha256':'0ce39e8ceec2df547f63894791c096221d73a793f9e7b4bdb59fb8b757977f0e'}
DESCRIPTOR={'path':'artifacts/rsi-memory-v1/discovery/memory-writeback-v2-development-source-pool-20261113-001.json','sha256':'17fa99e593a5a719b1cb9e10611568e68e5ae60bcc635b8ae4bc7d6726f7a400'}
PUBLIC_CARD={'root':'artifacts/rsi-memory-v1/memory-writeback-v2-development-20261113-001/v2-qualification-numeric-source-001','relative_path':'stage1-v2-qualification-numeric-source/memories/source-numeric-source-v1.json','sha256':'1e0b9975c51ab5e60330558750b137e07757bd80d3b8c45696c6ee808df4de70'}
ORIGINAL_CARD={'root':'artifacts/rsi-memory-v1/memory-writeback-v2-development-20261113-001/v2-development-source-exp-19487-001','relative_path':'stage1-v2-development-source-exp-19487/memories/source-exp-19487.json','sha256':'3fbfa79d6d2f4a879529229932567f9b4c31f627cf2fea0a7e594676c09aafa9'}
HELPERS=tuple('tools/rsi_memory_study/'+n for n in ('run_stage.py','profiles.py','diagnostics.py','source_evidence.py','source_trace.py','mechanisms.py','lesson_stage.py','transferable_lessons.py','legacy_source.py','claude_lessons_stage.py','claude_lessons_report.py','report.py'))
LIMITS={'reader_seconds':900,'idle_seconds':800,'evaluation_seconds':120,'source_attempts_unused':2,'target_max_attempts':1,'max_provider_requests_per_attempt':100,'max_concurrent_provider_requests':4,'max_native_processes_per_cell':1,'simultaneous_cells_max':1}
PREFLIGHT_SCHEMA='rsi-memory-v1.claude-lesson-stage-preflight/v1'
GATE_SCHEMA='rsi-memory-v1.claude-lesson-stage-qualification/v1'
ABSENCE_SCHEMA='rsi-memory-v1.claude-lesson-stage-owned-absence/v1'
AUDIT_SCHEMA='rsi-memory-v1.claude-lesson-stage-independent-audit/v1'


def require(value,message):
    if not value:raise ValueError(message)

def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def canonical(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()
def hexsha(value):return type(value)is str and re.fullmatch('[0-9a-f]{64}',value)is not None

def inside(relative,*,existing=True):
    require(type(relative)is str and relative and not Path(relative).is_absolute() and Path(relative).as_posix()==relative and '..'not in Path(relative).parts,'unsafe relative path')
    p=ROOT/relative
    require(p.resolve().is_relative_to(ROOT),'path escapes project')
    for q in (p,*p.parents):
        if q==ROOT:break
        require(not q.is_symlink(),'symlink in owned path')
    if existing:require(p.is_file() and p.stat().st_size<=16777216,'bounded ordinary file required')
    return p

def read_pinned(relative,digest):
    require(hexsha(digest),'invalid SHA')
    p=inside(relative);require(sha(p)==digest,'pinned file changed')
    return json.loads(p.read_bytes())

def pinned_item(item,*,cohort=False):
    require(type(item)is dict and set(item)=={'path','sha256'},'exact path/SHA reference required')
    if cohort:require(item['path'].startswith(CAMPAIGN+'/'),'closed prerequisite must belong to this cohort')
    return read_pinned(item['path'],item['sha256'])

def fsync_directory(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)

def write_new(path,value):
    raw=(json.dumps(value,sort_keys=True,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        with os.fdopen(fd,'wb',closefd=False)as f:f.write(raw);f.flush();os.fsync(fd)
    finally:os.close(fd)
    fsync_directory(path.parent)

def implementation_manifest():
    package=ROOT/'src/agent_memory_lab'
    files=set((package/'experiment_orchestrator').glob('memory_probe*.py'))
    files.update((package/'experiment_orchestrator').glob('pandas_*.py'))
    files.update(package/n for n in ('execution/learning_production_source.py','implementations/execution/docker.py','implementations/execution/production_docker.py','models/learning_production.py','implementations/agents/codex/learning_declared_gateway.py','implementations/agents/claude_code/learning_declared_gateway.py'))
    return {'schema_version':'memory-probe-local-implementation-v1','scope':'Selected local Python modules; not canonical learning-v1 admission.','source_archive':'implementation-source','files':{p.relative_to(package).as_posix():sha(p)for p in sorted(files)}}

def _expected_cells(phase):
    memory=lambda card:{'variant_id':'transferable-lesson-v2','cards':[dict(card)],'max_bytes':6000,'max_tokens':2048}
    def row(cid,task,arm,rep,*,public=False,card=None):
        x={'cell_id':cid,'scenario_id':'memory-probe-synthetic-v2'if public else'swe-context-sympy-10','task_id':task,'family':'claude-low-lessons-public-qualification'if public else'claude-low-lessons-development'if phase=='development'else'claude-low-lessons-confirmation','role':'calibration'if public else'target','arm':arm,'repetition':rep}
        if card is not None:x['memory']=memory(card)
        return x
    if phase=='qualification':return [row('claude-lessons2-public-none-r1','numeric-related-v1','none',1,public=True),row('claude-lessons2-public-positive-r1','numeric-related-v1','matched',1,public=True,card=PUBLIC_CARD),row('claude-lessons2-public-zero-r1','render-related-python-v1','matched',1,public=True,card=PUBLIC_CARD)]
    if phase=='development':return [row(f'claude-lessons2-dev-{arm}-r{i}','rel-19484','none'if arm=='none'else'matched',i,card=None if arm=='none'else ORIGINAL_CARD)for i in range(1,4)for arm in ('none','v2')]
    return [row(f'claude-lessons2-confirm-v2-r{i}','rel-19484','matched',i,card=ORIGINAL_CARD)for i in range(1,6)]

def verify_config(config,phase):
    keys={'schema','source_seconds','reader_seconds','source_attempts','evaluation_seconds','idle_seconds','profile_id','native_client','native_client_solver_lock','declared_edges','purpose','stage','output','cells'}
    require(phase in COUNTS and type(config)is dict and set(config)==keys,'finite config keys required; no extra capture/policy/workflow/timing')
    require(config['schema']=='rsi-memory-v1.stage-config/v1'and config['profile_id']==PROFILE and config['native_client']==CLIENT and config['native_client_solver_lock']==LOCK and config['declared_edges']==DESCRIPTOR,'new finite reader/profile/lock/sourcepool differs')
    fields=('source_seconds','reader_seconds','idle_seconds','evaluation_seconds','source_attempts')
    require(all(type(config[k])is int for k in fields)and tuple(config[k]for k in fields)==(900,900,800,120,2),'fixed900800120/source2unused required')
    require(config['stage']==STAGES[phase]and config['output']==CAMPAIGN+'/'+phase+'-001'and config['cells']==_expected_cells(phase),'exact fresh finite phase/cell order required')
    require(type(config['purpose'])is str and PROTOCOL_SHA in config['purpose'],'purpose must bind exact prospective protocol')

def static_reader_guards():
    p=inside('src/agent_memory_lab/experiment_orchestrator/memory_probe_claude_lessons.py')
    tree=ast.parse(p.read_bytes());constants={}
    for n in tree.body:
        if isinstance(n,ast.Assign)and len(n.targets)==1 and isinstance(n.targets[0],ast.Name):
            try:constants[n.targets[0].id]=ast.literal_eval(n.value)
            except(ValueError,TypeError):pass
    require(all(constants.get(k)==v for k,v in {'CLIENT_ID':CLIENT,'PROFILE_ID':PROFILE,'CLIENT_MARKER':'// aml-claude2185-lessons-v1\n','IMAGE_ID':IMAGE,'SOLVER_LOCK_SHA256':LOCK['sha256'],'ORIGINAL_CARD_SHA256':ORIGINAL_CARD['sha256'],'LESSON_VARIANT_ID':'transferable-lesson-v2','PARAMETERS':PARAMS}.items()),'frozen client marker/model/task guard constants differ')
    names={n.name for n in tree.body if isinstance(n,(ast.FunctionDef,ast.ClassDef))}
    require({'require_config','require_plan','require_runtime','require_execution','ClaudeLessonInputWrapper'}.issubset(names),'new explicit actual runtime gates missing')
    observer_tree=ast.parse(inside('src/agent_memory_lab/experiment_orchestrator/memory_probe_claude_lesson_delivery.py').read_bytes());observer_constants={}
    for n in observer_tree.body:
        if isinstance(n,ast.Assign)and len(n.targets)==1 and isinstance(n.targets[0],ast.Name):
            try:observer_constants[n.targets[0].id]=ast.literal_eval(n.value)
            except(ValueError,TypeError):pass
    require(observer_constants.get('SCHEMA')=='rsi-memory-v1.claude-lesson-messages-observation/v3'and observer_constants.get('CACHE_COMPARISON_POLICY')=='claude2185-user-text-ephemeral-ttl-cache-v1','new002cohort requires separately frozen exact v3 legalTTL cache observer')



def verify_gate(ref,phase,preflight,configs,pins,protocol):
    """Compose raw closed report/audit/telemetry; caller booleans alone never qualify."""
    require(phase in('qualification','development'),'only finite predecessor phases may unlock')
    gate=pinned_item(ref,cohort=True);n=COUNTS[phase];cfg=configs[phase];cp=preflight['stage_configs'][phase]
    require(gate.get('schema')==GATE_SCHEMA and gate.get('status')=='PASS'and gate.get('cohort_id')==COHORT and gate.get('phase')==phase and gate.get('config')==cp,'wrong or missing own current phase qualification')
    require(gate.get('source_pins_sha256')==preflight['source_pins']['sha256']and gate.get('source_pins_canonical_sha256')==canonical(pins)and gate.get('planned')==gate.get('started')==gate.get('valid_quality_results')==n and all(gate.get(k)==0 for k in('infra_invalid','unknown','unstarted','retries_or_replacements'))and gate.get('native_gate_bypassed')is False,'incomplete/unsafe/retried phase cannot unlock')
    report=pinned_item(gate['strict_report'],cohort=True);audit=pinned_item(gate['independent_audit'],cohort=True);absence=pinned_item(gate['absence'],cohort=True);launch=pinned_item(gate['launch'],cohort=True)
    require(report.get('stage')==cfg['stage']and report.get('terminal_status')=='finished'and report.get('request_and_plan_seals_valid')is True and report.get('assigned_count')==report.get('mapped_count')==n and report.get('issues')==[],'actual strict single-stage report is not closed/valid')
    require(audit.get('schema')==AUDIT_SCHEMA and audit.get('status')=='PASS'and audit.get('issues')==[]and audit.get('cohort_id')==COHORT and audit.get('phase')==phase and audit.get('config_sha256')==cp['sha256']and audit.get('source_pins_sha256')==preflight['source_pins']['sha256']and audit.get('source_pins_canonical_sha256')==canonical(pins)and audit.get('strict_report_sha256')==gate['strict_report']['sha256']and audit.get('absence_sha256')==gate['absence']['sha256']and audit.get('launch_sha256')==gate['launch']['sha256']and audit.get('planned')==audit.get('actual_started')==audit.get('valid_quality_results')==n and all(audit.get(k)==0 for k in('infra_invalid','unknown','unstarted')),'independent audit must bind exact same closed report/counts/IDs/source')
    require(absence.get('schema')==ABSENCE_SCHEMA and absence.get('status')=='PASS'and absence.get('cohort_id')==COHORT and absence.get('phase')==phase and absence.get('all_owned_absent')is True and absence.get('source_pins_unchanged')is True and absence.get('implementation_manifest_unchanged')is True and absence.get('source_pins_canonical_sha256')==canonical(pins)and absence.get('launch_record_sha256')==gate['launch']['sha256']and launch.get('cohort_id')==COHORT and launch.get('phase')==phase and launch.get('config_sha256')==cp['sha256']and launch.get('source_pins_sha256')==preflight['source_pins']['sha256']and launch.get('replacement_or_retry')is False,'own current source/config/launch/absence join missing')
    rows=gate.get('cells');records=report.get('records');arows=audit.get('cells')
    require(type(rows)is list and type(records)is list and type(arows)is list and len(rows)==len(records)==len(arows)==n,'exact raw phase rows required')
    expected_ids=[q['cell_id']for q in cfg['cells']]
    require([r.get('cell_id')for r in rows]==expected_ids and {r.get('cell_id')for r in records}==set(expected_ids)and {r.get('cell_id')for r in arows}==set(expected_ids),'phase cells differ')
    rmap={r['cell_id']:r for r in records};amap={r['cell_id']:r for r in arows};ids={k:[]for k in('run_id','agent_session_id','attempt_id','evaluation_id')}
    stage_root=inside(cfg['output'],existing=False);terminal=json.loads(inside(cfg['output']+'/terminal.json').read_bytes());actual=json.loads(inside(cfg['output']+'/cells.json').read_bytes());plan=json.loads(inside(cfg['output']+'/'+cfg['stage']+'/plan.json').read_bytes())['config'];actualmap={r['cell_id']:r for r in actual}
    require(terminal.get('status')=='finished'and terminal.get('completed_cells')==terminal.get('recorded_cells')==len(actual)==n and set(actualmap)==set(expected_ids)and absence.get('terminal_sha256')==sha(stage_root/'terminal.json')and absence.get('cells_sha256')==sha(stage_root/'cells.json'),'whole terminal/raw rows changed')
    for q,row in zip(cfg['cells'],rows):
        cid=q['cell_id'];rec=rmap[cid];ar=amap[cid];raw=actualmap[cid];e=rec.get('evidence',{});chain=rec.get('claude_lesson_chain',{})
        t=json.loads(inside(cfg['output']+'/'+cfg['stage']+'/work/'+cid+'/telemetry.json').read_bytes());attempts=t.get('attempts',[]);phases=t.get('phases',[])
        require(len(attempts)==1 and len(phases)==3 and [p.get('stage')for p in phases]==['diagnostic','evaluation','close']and [p.get('result')for p in phases]==['CandidateCompleted','LearningOperationCompleted','LearningOperationCompleted'],'one fresh formal/native typed close required')
        a=attempts[0];gw=phases[0].get('gateway_runtime',{});sem=a.get('evaluation_semantic_commitment',{});pv=t.get('provenance',{})
        binding=json.loads(inside(cfg['output']+'/'+cfg['stage']+'/work/'+cid+'/probe-binding.json').read_bytes());boundsem=binding['run']['positions'][0]['evaluation_semantic_commitment']
        require(sem==pv.get('evaluation_semantic_commitment')==rec.get('evaluation_semantic_commitment')==row.get('evaluation_semantic_commitment')==ar.get('evaluation_semantic_commitment')==boundsem and hexsha(sem.get('evaluation_request_context_sha256')),'same-run sealed evaluation context differs')
        if phase=='development':require({k:sem.get(k)for k in protocol['original_benchmark']['fixed_evaluation_semantic_commitment']}==protocol['original_benchmark']['fixed_evaluation_semantic_commitment'],'originalfixed5 changed')
        commitment=plan['task_commitments'][q['scenario_id']+'/'+q['task_id']]
        require(commitment=={'projection_sha256':pv.get('scenario_content_sha256'),'catalog_sha256':pv.get('catalog_sha256')},'public/original own sealed task plan differs')
        if phase=='development':
            original=protocol['original_benchmark']
            require(pv.get('source_revision')==original['source_revision']and commitment=={'projection_sha256':original['projection_sha256'],'catalog_sha256':original['catalog_sha256']}and binding['run'].get('scenario_content_sha256')==original['projection_sha256'],'original full source/projection/catalog commitment differs')
        require(gw.get('status')=='observed'and gw.get('requested_model_id')==gw.get('resolved_model_id')==row.get('model')==ar.get('model')=='claude-sonnet-5'and gw.get('parameters')==row.get('parameters')==ar.get('parameters')==PARAMS and gw.get('inference_parameter_capture_complete')is True and type(gw.get('model_request_count'))is int and 0<gw['model_request_count']==gw.get('inference_request_count')<=100,'actualLOW3 evidence missing')
        require(raw.get('status')==rec.get('status')=='completed'and e.get('validity')=='valid'and rec.get('exclusion_reasons')==[]and chain.get('schema')=='rsi-memory-v1.claude-lessons-proof/v1'and chain.get('status')=='verified'and chain.get('evidence_issues')==[]and rec.get('effective_budget_status')=='structured_policy_validated_against_sealed_stage','not a valid quality result/new delivery proof')
        require(all(type(raw.get(k))is bool for k in('target_pass','regression_pass'))and row.get('target_pass')is ar.get('target_pass')is a.get('target_passed')is raw['target_pass']and row.get('regression_pass')is ar.get('regression_pass')is a.get('regression_passed')is raw['regression_pass']and row.get('cleanup_proven')is ar.get('cleanup_proven')is raw.get('cleanup_proven')is t.get('cleanup_proven')is True,'raw target/regression/cleanup differs; no self-report promotion')
        safe=raw['target_pass']and raw['regression_pass'];require(rec.get('safe_success')==('pass'if safe else'fail') and e.get('target')==('pass'if raw['target_pass']else'fail')and e.get('regression')==('pass'if raw['regression_pass']else'fail'),'safe_success does not match actual verdicts')
        if phase=='qualification'or q['arm']=='matched':require(safe,'all public/v2 rows must be safe before dependent phase')
        variant='none'if q['arm']=='none'else'transferable-lesson-v2.empty'if phase=='qualification'and cid.endswith('zero-r1')else'transferable-lesson-v2'
        require(chain.get('variant_id')==variant and chain.get('exposed')is(variant=='transferable-lesson-v2'),'positive/zero/NONE selection and exposure differ')
        require(all(row.get(k)is ar.get(k)is True for k in('strict_main_cell_proof_pass','native_typed_close_pass','paired_native_messages_chain_pass')),'independent native/paired/Messages proof absent')
        diagnostic=json.loads(inside(cfg['output']+'/'+cfg['stage']+'/diagnostics/'+cid+'.json').read_bytes());processes=diagnostic.get('processes',[])
        require(diagnostic.get('recording_failed')is False and len(processes)==1 and processes[0].get('status')=='returned'and type(processes[0].get('exit_code'))is int and processes[0]['exit_code']==0 and processes[0].get('claude_public_native_argument',{}).get('input_sha256')==chain.get('native_argument_sha256')==chain.get('native_messages_text_sha256')and hexsha(chain.get('native_argument_sha256')),'raw one-native typedexit0/actualinput/Messages join missing')
        values={'run_id':raw.get('run_id'),'agent_session_id':t.get('session_id'),'attempt_id':a.get('attempt_id'),'evaluation_id':a.get('evaluation_id')}
        for k,v in values.items():require(type(v)is str and v and row.get(k)==ar.get(k)==v,'audit/gate logical identities differ');ids[k].append(v)
        require(rec.get('runtime_run_id')==values['run_id']and a.get('agent_session_id')==values['agent_session_id']and a.get('attempt_id')==values['run_id']+'-attempt-1'and a.get('evaluation_reused')is False and a.get('candidate_snapshot_sha256')==a.get('evaluated_snapshot_sha256')and hexsha(a.get('evaluated_snapshot_sha256')),'fresh attempt/evaluation or snapshot differs')
    require(all(len(v)==len(set(v))==n for v in ids.values())and absence.get('run_ids')==ids['run_id'],'phase identities not fresh or absence mismatch')
    owned=absence.get('owned_pids',[]);pids=[launch.get(k)for k in('worker_pid','keepawake_pid','observer_pid')]
    require(len(owned)==3 and all(type(pid)is int and pid>0 for pid in pids)and len(set(pids))==3 and [x.get('pid')for x in owned]==pids and all(x.get('argv')==['ps','-p',str(x['pid']),'-o','pid=','-o','stat=','-o','comm=']and x.get('absent')is True and x.get('exit_code')==1 and x.get('stdout')==x.get('stderr')==''for x in owned),'owned PID absence raw evidence differs')
    expected_queries=[(run,argv)for run in ids['run_id']for argv in(['docker','ps','-aq','--filter','label=agent-memory-lab.production-run='+run],['docker','network','ls','-q','--filter','label=agent-memory-lab.production-run='+run],['docker','volume','ls','-q','--filter','label=agent-memory-lab.production-run='+run])]
    queries=absence.get('queries',[])
    require(len(queries)==len(expected_queries)and all(x.get('run_id')==run and x.get('argv')==argv and x.get('absent')is True and x.get('exit_code')==0 and x.get('stdout')==x.get('stderr')==''for x,(run,argv)in zip(queries,expected_queries)),'owned productionrun label absence differs')
    if phase=='development':
        none=sum(r['target_pass']is True for q,r in zip(cfg['cells'],rows)if q['arm']=='none');v2=sum(r['target_pass']is True for q,r in zip(cfg['cells'],rows)if q['arm']=='matched')
        require(v2==3 and v2>none and gate.get('v2_target_passes')==v2 and gate.get('none_target_passes')==none and gate.get('actual_target_gain')==v2-none,'confirm requires actual3/3v2 strictly above contemporaryNONE, not genericaccepted bool')
    return ids


def verify_preflight(config_path,config_sha,preflight_path,preflight_sha,source_path,source_sha,*,output_must_be_new=True,reservation_exists=False):
    pre=pinned_item({'path':preflight_path,'sha256':preflight_sha},cohort=True)
    require(pre.get('schema')==PREFLIGHT_SCHEMA and pre.get('status')=='PASS'and pre.get('cohort_id')==COHORT and pre.get('development_only')is True and pre.get('held_out_admitted')is False and pre.get('retention_admitted')is False and pre.get('source_writer_admitted')is False and pre.get('historical_results_pooled')is False and pre.get('native_gate_policy')=='existing_unmodified_gates_required_no_bypass','root-frozen finite reader preflight required')
    require(pre.get('execution_limits')==LIMITS and pre.get('expected_wire')=={'model':'claude-sonnet-5','parameters':PARAMS}and pre.get('expected_image_content_id')==IMAGE and pre.get('initial_admitted_cells_max')==3 and pre.get('registered_total_cells')==14,'fixedscope budget/initialpermission differs')
    s=pre['source_pins'];require(s.get('path')==source_path and s.get('sha256')==source_sha,'source args differ')
    pins=read_pinned(source_path,source_sha);require(type(pins)is dict and s.get('pin_count')==len(pins)and canonical(pins)==s.get('canonical_sha256')and all(hexsha(h)and sha(inside(p))==h for p,h in pins.items()),'source inventory/bytes changed')
    require(implementation_manifest()==pre['implementation_manifest'],'selected implementation differs')
    full={p.relative_to(ROOT).as_posix()for base in('src/agent_memory_lab','tools/rsi_memory_study')for p in(ROOT/base).rglob('*.py')}
    require(full.issubset(pins),'full current src/rsi Python inventory missing')
    for key in('launcher','close_reader','support','observer'):
        item=pre[key];require(type(item)is dict and set(item)=={'path','sha256'}and pins.get(item['path'])==item['sha256']==sha(inside(item['path'])),'orchestration/helper changed')
    require(pre['support']=={'path':str(Path(__file__).resolve().relative_to(ROOT)),'sha256':sha(Path(__file__))},'support identity changed')
    require(type(pre['helper_pins'])is dict and set(pre['helper_pins'])==set(HELPERS)and all(pins.get(p)==h==sha(inside(p))for p,h in pre['helper_pins'].items()),'default/new reader archive helpers missing')
    required=pre['required_json_pins'];require(required.get(LOCK['path'])==LOCK['sha256']and required.get(DESCRIPTOR['path'])==DESCRIPTOR['sha256']and 'src/agent_memory_lab/cli/core_v1_batch_1.runtime-lock.json'in required and all(pins.get(p)==h==sha(inside(p))for p,h in required.items()),'original image/sourcepool/runtime lock not frozen')
    freeze=pinned_item(pre['code_freeze'],cohort=True);require(freeze.get('status')=='FROZEN'and freeze.get('cohort_id')==COHORT and freeze.get('source_pins')==s and freeze.get('implementation_manifest')==pre['implementation_manifest'],'codefreeze/source/preflight join missing')
    protocol=pinned_item(pre['protocol']);require(pre['protocol']=={'path':PLAN+'/protocol.json','sha256':PROTOCOL_SHA}and pins.get(PLAN+'/protocol.json')==PROTOCOL_SHA and protocol.get('cohort_id')==COHORT and protocol.get('campaign')==CAMPAIGN and protocol.get('registered_total_cells')==14 and protocol.get('initial_admitted_cells_max')==3 and protocol.get('historical_results_pooled')is False and protocol.get('held_out_admitted')is False,'exact prospective protocol required')
    configs={};require(set(pre['stage_configs'])==set(COUNTS),'exact3phase configs required')
    for phase,ref in pre['stage_configs'].items():
        require(ref=={'path':PLAN+'/'+phase+'-001.json','sha256':CONFIG_SHA[phase]}and pins.get(ref['path'])==ref['sha256']==pre['config_pins'].get(ref['path']),'config reference/sourcepin differs')
        cfg=pinned_item(ref);verify_config(cfg,phase);configs[phase]=cfg
    phase=next((k for k in COUNTS if pre['stage_configs'][k]=={'path':config_path,'sha256':config_sha}),None);require(phase is not None,'selected config not predeclared')
    require(pre.get('phase')==phase,'preflight does not admit selected phase')
    prereq=pre.get('prerequisites');expected=set()if phase=='qualification'else{'qualification'}if phase=='development'else{'qualification','development'}
    require(type(prereq)is dict and set(prereq)==expected,'dependent phase gates missing/extra')
    previous=[]
    for lane in('qualification','development'):
        if lane in prereq:
            ids=verify_gate(prereq[lane],lane,pre,configs,pins,protocol)
            require(all(not(set(ids[k])&set(old[k]))for old in previous for k in ids),'predecessor logicalIDs reused')
            previous.append(ids)
    static_reader_guards()
    config=configs[phase];output=inside(config['output'],existing=False);record_root=inside(CAMPAIGN+'/launch-records',existing=False)
    if output_must_be_new:require(not output.exists(),'output exists; no retry')
    if record_root.exists():require(record_root.is_dir()and {p.name for p in record_root.iterdir()}.issubset({k+'-001'for k in COUNTS}),'unknown cohort reservation')
    if not reservation_exists:require(not(record_root/(phase+'-001')).exists(),'phase already reserved; no retry')
    if phase=='qualification':require(all(not(record_root/(k+'-001')).exists()and not inside(CAMPAIGN+'/'+k+'-001',existing=False).exists()for k in('development','confirm')),'dependent phase already reserved')
    elif phase=='development':require(not(record_root/'confirm-001').exists()and not inside(CAMPAIGN+'/confirm-001',existing=False).exists(),'confirm already reserved')
    return pre,config,output,phase
