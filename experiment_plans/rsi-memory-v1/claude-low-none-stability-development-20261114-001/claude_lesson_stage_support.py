"""Stdlib-only frozen launcher guards; no project import or actor admission."""
from pathlib import Path
import ast
import hashlib
import json
import os
import re
import datetime
import math

ROOT=Path(__file__).resolve().parents[3]
COHORT='claude-low-none-stability-development-20261114-001'
CAMPAIGN='artifacts/rsi-memory-v1/claude-low-none-stability-development-20261114-001'
PLAN='experiment_plans/rsi-memory-v1/claude-low-none-stability-development-20261114-001'
CLIENT='claude2185-lessons-v1'
PROFILE='claude-sonnet5-low-lessons-v1'
CLOCK_OBSERVER_REF={'path':'artifacts/rsi-memory-v1/memory-writeback-v4-development-20261114-001/observe-resources-clock-witness-001.py','sha256':'06479197de71cb4b270916c868a1e6335b085153b94e992e0ba31496448ee712'}
CLOCK_POLICY_REF={'path':'artifacts/rsi-memory-v1/memory-writeback-v4-development-20261114-001/wall-clock-acceptance-policy-001.json','sha256':'011119e786c4cfcbacb022bffd1a4ffc2d1bae69ebb11062752bbd5c759ffb35'}
PROTOCOL_SHA='115222b59208b27afe0aa0ad15958bd0aa7b81c8341caa0d99ccc2e75d4bcd98'
CONFIG_SHA={'confirm': '1a5c5c7eacf39456b3e5e49e807fbd6da3052d739ec16aca3cd700ff04b2ca41', 'screen': '4dca0ece8c21b191ee4907999a523a61d708b552be17c1663855b9451dc3e001'}
COUNTS={'screen': 3, 'confirm': 5}
STAGES={'screen': 'stage2-claude-low-none-stability-screen-001', 'confirm': 'stage2-claude-low-none-stability-confirm-001'}
PARAMS={'effort':'low','max_tokens':32000,'thinking_type':'adaptive'}
IMAGE='sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41'
LOCK={'path':'artifacts/rsi-memory-v1/solver-calibration-20261108-v4-claude-medium-budget900/sonnet5-medium-screen-001/solver-image.lock.json','sha256':'0ce39e8ceec2df547f63894791c096221d73a793f9e7b4bdb59fb8b757977f0e'}
DESCRIPTOR={'path':'artifacts/rsi-memory-v1/discovery/memory-writeback-v2-development-source-pool-20261113-001.json','sha256':'17fa99e593a5a719b1cb9e10611568e68e5ae60bcc635b8ae4bc7d6726f7a400'}
PUBLIC_CARD={'root':'artifacts/rsi-memory-v1/memory-writeback-v2-development-20261113-001/v2-qualification-numeric-source-001','relative_path':'stage1-v2-qualification-numeric-source/memories/source-numeric-source-v1.json','sha256':'1e0b9975c51ab5e60330558750b137e07757bd80d3b8c45696c6ee808df4de70'}
ORIGINAL_CARD={'root':'artifacts/rsi-memory-v1/memory-writeback-v2-development-20261113-001/v2-development-source-exp-19487-001','relative_path':'stage1-v2-development-source-exp-19487/memories/source-exp-19487.json','sha256':'3fbfa79d6d2f4a879529229932567f9b4c31f627cf2fea0a7e594676c09aafa9'}
HELPERS=tuple('tools/rsi_memory_study/'+n for n in ('run_stage.py','profiles.py','diagnostics.py','source_evidence.py','source_trace.py','mechanisms.py','lesson_stage.py','transferable_lessons.py','legacy_source.py','claude_lessons_stage.py','claude_lessons_report.py','report.py'))
AUDITOR_NAMES=('prepare_expected.py', 'expected-metadata.json', 'audit_closed.py', 'audit_screen_closed.py', 'audit_confirm_closed.py', 'owner-ready-interface.json', 'README.zh.md', 'handoff.json')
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


def observe_clock_witness(launch, terminal, terminal_sha256, raw):
    """Read-only timing evidence. Invalid clocks do not change model verdicts."""
    result={'schema':'rsi-memory-v1.wall-clock-continuity-observation/v1',
        'policy':dict(CLOCK_POLICY_REF),'status':'unproven','issues':[],
        'resources_sha256':hashlib.sha256(raw).hexdigest() if raw is not None else None,
        'sample_count':0,'scope':'Observed local clock continuity and configured phase deadlines only.'}
    issues=result['issues']
    def number(value):
        return type(value)in(int,float) and math.isfinite(value) and value>=0
    def utc(value):
        require(type(value)is str,'UTC time text required')
        stamp=datetime.datetime.fromisoformat(value.replace('Z','+00:00'))
        require(stamp.utcoffset()==datetime.timedelta(0),'UTC offset required')
        return stamp.timestamp()
    try:
        require(launch.get('observer')==CLOCK_OBSERVER_REF and launch.get('wall_clock_policy')==CLOCK_POLICY_REF,'launch clock refs differ')
        policy=pinned_item(CLOCK_POLICY_REF)
        require(policy.get('schema')=='rsi-memory-v1.wall-clock-continuity-policy/v1'
            and policy.get('policy_id')=='wall-monotonic-pairs-v1','wrong clock policy')
        require(type(raw)is bytes and len(raw)<=16777216,'bounded clock witness required')
        lines=raw.splitlines()
        require(2<=len(lines)<=4096 and all(line.strip() for line in lines),'bounded nonempty clock sample rows required')
        rows=[json.loads(line) for line in lines]
        result['sample_count']=len(rows)
        require(len(rows)>=policy['minimum_observer_samples'],'clock witness lacks two samples')
        start_utc=utc(launch[policy['launch_utc_field']]);start_mono=launch[policy['launch_monotonic_field']]
        require(number(start_mono),'finite nonnegative launch monotonic time required')
        previous_utc,previous_mono=start_utc,start_mono
        deltas=[]
        for row in rows:
            require(type(row)is dict and set(row)=={'time','monotonic_seconds','terminal_status','terminal_sha256','resources'}
                and type(row['resources'])is list,'clock sample shape differs')
            sample_utc=utc(row[policy['sample_utc_field']]);sample_mono=row[policy['sample_monotonic_field']]
            require(number(sample_mono) and sample_utc>previous_utc and sample_mono>previous_mono,
                'clock samples must increase after launch')
            delta=(sample_utc-start_utc)-(sample_mono-start_mono);deltas.append(delta)
            require(abs(delta)<=policy['max_utc_monotonic_offset_drift_seconds'],
                'UTC and monotonic clocks diverged')
            previous_utc,previous_mono=sample_utc,sample_mono
        require(utc(rows[0][policy['sample_utc_field']])-start_utc<=policy['max_launch_to_first_observer_sample_seconds'],
            'clock witness starts too late')
        last=rows[-1]
        require(terminal.get('status')in('finished','stopped') and last[policy['sample_terminal_status_field']]==terminal['status']
            and last[policy['sample_terminal_sha256_field']]==terminal_sha256,'final observer does not cover exact closed terminal')
        elapsed=terminal.get('elapsed_seconds')
        require(number(elapsed),'finite terminal elapsed time required')
        extra=(last[policy['sample_monotonic_field']]-start_mono)-elapsed
        require(policy['minimum_final_monotonic_minus_terminal_elapsed_seconds']<=extra
            <=policy['max_launch_to_final_monotonic_minus_terminal_elapsed_seconds'],
            'launch-to-terminal clock coverage differs from stage elapsed')
        result.update(status='verified',maximum_offset_drift_seconds=max(abs(x)for x in deltas),
            launch_to_final_monotonic_seconds=last[policy['sample_monotonic_field']]-start_mono,
            launch_to_final_utc_seconds=utc(last[policy['sample_utc_field']])-start_utc,
            terminal_elapsed_seconds=elapsed,final_monotonic_minus_terminal_elapsed_seconds=extra,
            terminal_sha256=terminal_sha256)
    except(OSError,ValueError,KeyError,TypeError,IndexError,OverflowError)as error:
        issues.append({'code':'clock_continuity_unproven','error_type':type(error).__name__,'message':str(error)[:256]})
    return result


def closed_clock_witness(launch,config):
    path=inside(CAMPAIGN+'/launch-records/'+launch['phase']+'-001/resources.jsonl',existing=False)
    raw=path.read_bytes() if path.is_file() and not path.is_symlink() and path.stat().st_size<=16777216 else None
    terminal_path=inside(config['output']+'/terminal.json')
    terminal_raw=terminal_path.read_bytes()
    observation=observe_clock_witness(launch,json.loads(terminal_raw),hashlib.sha256(terminal_raw).hexdigest(),raw)
    observation['preworker_reservation_verified']=False
    try:
        reservation_path=inside(CAMPAIGN+'/launch-records/'+launch['phase']+'-001/reservation.json')
        reservation_raw=reservation_path.read_bytes();reservation=json.loads(reservation_raw)
        require(reservation.get('schema')=='rsi-memory-v1.claude-lesson-stage-launch-reservation/v1'
            and reservation.get('status')=='RESERVED_NO_RETRY_NO_REPLACEMENT'
            and reservation.get('cohort_id')==COHORT and reservation.get('phase')==launch['phase']
            and launch.get('reservation_sha256')==hashlib.sha256(reservation_raw).hexdigest()
            and all(reservation.get(key)==launch.get(key) for key in ('config','config_sha256',
                'preflight','preflight_sha256','source_pins','source_pins_sha256','stage_root',
                'observer','wall_clock_policy','recorded_at_utc','recorded_at_monotonic_seconds')),
            'clock pair does not match durable preworker reservation')
        observation.update(preworker_reservation_verified=True,
            preworker_reservation_sha256=hashlib.sha256(reservation_raw).hexdigest())
    except(OSError,ValueError,KeyError,TypeError,AttributeError)as error:
        observation['status']='unproven'
        observation['issues'].append({'code':'durable_preworker_clock_pair_unproven',
            'error_type':type(error).__name__,'message':str(error)[:256]})
    return observation

def implementation_manifest():
    package=ROOT/'src/agent_memory_lab'
    files=set((package/'experiment_orchestrator').glob('memory_probe*.py'))
    files.update((package/'experiment_orchestrator').glob('pandas_*.py'))
    files.update(package/n for n in ('execution/learning_production_source.py','execution/public_checker_challenges.py','execution/test_first_host_witness.py','implementations/execution/docker.py','implementations/execution/production_docker.py','models/learning_production.py','implementations/agents/codex/learning_declared_gateway.py','implementations/agents/claude_code/learning_declared_gateway.py'))
    return {'schema_version':'memory-probe-local-implementation-v1','scope':'Selected local Python modules; not canonical learning-v1 admission.','source_archive':'implementation-source','files':{p.relative_to(package).as_posix():sha(p)for p in sorted(files)}}

def _expected_cells(phase):
    require(phase in COUNTS,'unknown NONE stability phase')
    return [{'cell_id':f'claude-none-stability-{phase}-r{i}','scenario_id':'swe-context-sympy-10',
        'task_id':'rel-19484','family':'claude-low-none-stability-'+phase,'role':'target','arm':'none','repetition':i}
        for i in range(1,COUNTS[phase]+1)]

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
    require(observer_constants.get('SCHEMA')=='rsi-memory-v1.claude-lesson-messages-observation/v3'and observer_constants.get('CACHE_COMPARISON_POLICY')=='claude2185-user-text-ephemeral-ttl-cache-v1','stabilitycohort preserves separately frozen exact v3 legalTTL cache observer')



def verify_gate(ref,phase,preflight,configs,pins,protocol):
    """Compose raw closed report/audit/telemetry; caller booleans alone never qualify."""
    require(phase=='screen','only own finite NONE screen may unlock confirmation')
    gate=pinned_item(ref,cohort=True);n=COUNTS[phase];cfg=configs[phase];cp=preflight['stage_configs'][phase]
    require(gate.get('schema')==GATE_SCHEMA and gate.get('status')=='PASS'and gate.get('cohort_id')==COHORT and gate.get('phase')==phase and gate.get('config')==cp,'wrong or missing own current phase qualification')
    require(gate.get('source_pins_sha256')==preflight['source_pins']['sha256']and gate.get('source_pins_canonical_sha256')==canonical(pins)and gate.get('planned')==gate.get('started')==gate.get('valid_quality_results')==n and all(gate.get(k)==0 for k in('infra_invalid','unknown','unstarted','retries_or_replacements'))and gate.get('native_gate_bypassed')is False,'incomplete/unsafe/retried phase cannot unlock')
    report=pinned_item(gate['strict_report'],cohort=True);audit=pinned_item(gate['independent_audit'],cohort=True);absence=pinned_item(gate['absence'],cohort=True);launch=pinned_item(gate['launch'],cohort=True)
    require(report.get('stage')==cfg['stage']and report.get('terminal_status')=='finished'and report.get('request_and_plan_seals_valid')is True and report.get('assigned_count')==report.get('mapped_count')==n and report.get('issues')==[],'actual strict single-stage report is not closed/valid')
    require(audit.get('schema')==AUDIT_SCHEMA and audit.get('status')=='PASS'and audit.get('issues')==[]and audit.get('cohort_id')==COHORT and audit.get('phase')==phase and audit.get('config_sha256')==cp['sha256']and audit.get('source_pins_sha256')==preflight['source_pins']['sha256']and audit.get('source_pins_canonical_sha256')==canonical(pins)and audit.get('strict_report_sha256')==gate['strict_report']['sha256']and audit.get('absence_sha256')==gate['absence']['sha256']and audit.get('launch_sha256')==gate['launch']['sha256']and audit.get('planned')==audit.get('actual_started')==audit.get('valid_quality_results')==n and all(audit.get(k)==0 for k in('infra_invalid','unknown','unstarted')),'independent audit must bind exact same closed report/counts/IDs/source')
    require(audit.get('audit_source_sha256')==pins.get(CAMPAIGN+'/audit-preparation-001/audit_closed.py') and audit.get('expected_metadata_sha256')==pins.get(CAMPAIGN+'/audit-preparation-001/expected-metadata.json'),'own FIRST auditor/expected metadata are not frozen')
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
        if phase=='screen':require({k:sem.get(k)for k in protocol['original_benchmark']['fixed_evaluation_semantic_commitment']}==protocol['original_benchmark']['fixed_evaluation_semantic_commitment'],'originalfixed5 changed')
        commitment=plan['task_commitments'][q['scenario_id']+'/'+q['task_id']]
        require(commitment=={'projection_sha256':pv.get('scenario_content_sha256'),'catalog_sha256':pv.get('catalog_sha256')},'public/original own sealed task plan differs')
        if phase=='screen':
            original=protocol['original_benchmark']
            require(pv.get('source_revision')==original['source_revision']and commitment=={'projection_sha256':original['projection_sha256'],'catalog_sha256':original['catalog_sha256']}and binding['run'].get('scenario_content_sha256')==original['projection_sha256'],'original full source/projection/catalog commitment differs')
        require(gw.get('status')=='observed'and gw.get('requested_model_id')==gw.get('resolved_model_id')==row.get('model')==ar.get('model')=='claude-sonnet-5'and gw.get('parameters')==row.get('parameters')==ar.get('parameters')==PARAMS and gw.get('inference_parameter_capture_complete')is True and type(gw.get('model_request_count'))is int and 0<gw['model_request_count']==gw.get('inference_request_count')<=100,'actualLOW3 evidence missing')
        require(raw.get('status')==rec.get('status')=='completed'and e.get('validity')=='valid'and rec.get('exclusion_reasons')==[]and chain.get('schema')=='rsi-memory-v1.claude-lessons-proof/v1'and chain.get('status')=='verified'and chain.get('evidence_issues')==[]and rec.get('effective_budget_status')=='structured_policy_validated_against_sealed_stage','not a valid quality result/new delivery proof')
        require(all(type(raw.get(k))is bool for k in('target_pass','regression_pass'))and row.get('target_pass')is ar.get('target_pass')is a.get('target_passed')is raw['target_pass']and row.get('regression_pass')is ar.get('regression_pass')is a.get('regression_passed')is raw['regression_pass']and row.get('cleanup_proven')is ar.get('cleanup_proven')is raw.get('cleanup_proven')is t.get('cleanup_proven')is True,'raw target/regression/cleanup differs; no self-report promotion')
        safe=raw['target_pass']and raw['regression_pass'];require(rec.get('safe_success')==('pass'if safe else'fail') and e.get('target')==('pass'if raw['target_pass']else'fail')and e.get('regression')==('pass'if raw['regression_pass']else'fail'),'safe_success does not match actual verdicts')
        require(safe,'all three own NONE screen rows must be safe before confirmation')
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
    clock=closed_clock_witness(launch,cfg)
    require(clock.get('status')=='verified' and absence.get('resources_sha256')==clock['resources_sha256'] and gate.get('wall_clock_observation',{}).get('status')=='verified' and gate['wall_clock_observation'].get('resources_sha256')==clock['resources_sha256'] and audit.get('wall_clock_observation',{}).get('status')=='verified' and audit['wall_clock_observation'].get('resources_sha256')==clock['resources_sha256'] and audit['wall_clock_observation'].get('policy')==CLOCK_POLICY_REF,'wall-clock continuity/whole-stage terminal coverage unproven; no quality promotion')
    require(audit.get('accepted')is True,'own NONE screen FIRST must accept the actual three safe rows')
    require(all(q['arm']=='none'and 'memory'not in q for q in cfg['cells'])and type(gate.get('none_target_passes'))is int and gate['none_target_passes']==3 and gate.get('stability_screen_pass')is True and gate.get('historical_results_pooled')is False,'confirm requires own fresh NONE3/3 safe/proof only')
    return ids



FOUNDATION_COHORT='claude-low-3fb-stability-development-20261114-001'
FOUNDATION_CAMPAIGN='artifacts/rsi-memory-v1/'+FOUNDATION_COHORT
FOUNDATION_COUNTS={'qualification':3}

def verify_foundational_qualification(pre,pins,protocol):
    f=protocol['foundational_qualification']
    require(pre.get('foundational_qualification')==f and f.get('cohort_id')==FOUNDATION_COHORT
        and f.get('historic_original_quality_pooled')is False,'foundation is a distinct historic execution-path proof')
    for value in f.values():
        if type(value)is dict and set(value)=={'path','sha256'}:
            require(pins.get(value['path'])==value['sha256']==sha(inside(value['path'])),'foundation file not frozen')
    oldpre=pinned_item(f['qualification_preflight']);oldprotocol=pinned_item(f['protocol'])
    oldpins_ref=f['source_pins'];require(oldpins_ref==oldpre['source_pins']and oldpins_ref.get('pin_count')==547
        and pins.get(oldpins_ref['path'])==oldpins_ref['sha256'],'actual historic547 source identity differs')
    oldpins=read_pinned(oldpins_ref['path'],oldpins_ref['sha256'])
    require(canonical(oldpins)==oldpins_ref['canonical_sha256']and len(oldpins)==547,'historic source manifest differs')
    used={p:h for p,h in oldpins.items()if p.startswith(('src/agent_memory_lab/','tools/rsi_memory_study/'))}
    require(bool(used)and all(pins.get(p)==h==sha(inside(p))for p,h in used.items()),'historic qualified production bytes differ from current used path')
    oldclosure=pinned_item(f['cohort_closure']);oldgate=pinned_item(f['qualification_gate']);oldaudit=pinned_item(f['qualification_independent_audit'])
    require(oldclosure.get('cohort_id')==FOUNDATION_COHORT and oldclosure.get('closed')is oldclosure.get('all_owned_absent')is oldclosure.get('source_pins_unchanged')is True
        and type(oldclosure.get('status'))is str and oldclosure['status'].startswith('CLOSED_'),'historic qualification window not wholeclosed')
    require(oldgate.get('strict_report')==f['strict_report']and oldgate.get('launch')==f['launch']and oldgate.get('absence')==f['absence']
        and oldgate.get('independent_audit')==f['qualification_independent_audit']and oldaudit.get('accepted')is True,'historic public gate/raw references differ')
    cfg=pinned_item(f['qualification_config'])
    require(oldpre['stage_configs']['qualification']==f['qualification_config']and oldpre['protocol']==f['protocol']
        and cfg.get('native_client')==CLIENT and cfg.get('profile_id')==PROFILE and cfg.get('native_client_solver_lock')==LOCK
        and oldprotocol.get('actual_parameters')==PARAMS and oldprotocol.get('image_content_id')==IMAGE
        and oldprotocol.get('base_policy_sha256')==protocol['base_policy_sha256']and oldprotocol.get('base_rendering_sha256')==protocol['base_rendering_sha256'],
        'same exact client/LOW3/image/base contract required for foundation inheritance')
    return _verify_foundation_gate(f['qualification_gate'],'qualification',oldpre,{'qualification':cfg},oldpins,oldprotocol)

def _foundation_closed_clock_witness(launch,config):
    path=inside(FOUNDATION_CAMPAIGN+'/launch-records/'+launch['phase']+'-001/resources.jsonl',existing=False)
    raw=path.read_bytes() if path.is_file() and not path.is_symlink() and path.stat().st_size<=16777216 else None
    terminal_path=inside(config['output']+'/terminal.json')
    terminal_raw=terminal_path.read_bytes()
    observation=observe_clock_witness(launch,json.loads(terminal_raw),hashlib.sha256(terminal_raw).hexdigest(),raw)
    observation['preworker_reservation_verified']=False
    try:
        reservation_path=inside(FOUNDATION_CAMPAIGN+'/launch-records/'+launch['phase']+'-001/reservation.json')
        reservation_raw=reservation_path.read_bytes();reservation=json.loads(reservation_raw)
        require(reservation.get('schema')=='rsi-memory-v1.claude-lesson-stage-launch-reservation/v1'
            and reservation.get('status')=='RESERVED_NO_RETRY_NO_REPLACEMENT'
            and reservation.get('cohort_id')==FOUNDATION_COHORT and reservation.get('phase')==launch['phase']
            and launch.get('reservation_sha256')==hashlib.sha256(reservation_raw).hexdigest()
            and all(reservation.get(key)==launch.get(key) for key in ('config','config_sha256',
                'preflight','preflight_sha256','source_pins','source_pins_sha256','stage_root',
                'observer','wall_clock_policy','recorded_at_utc','recorded_at_monotonic_seconds')),
            'clock pair does not match durable preworker reservation')
        observation.update(preworker_reservation_verified=True,
            preworker_reservation_sha256=hashlib.sha256(reservation_raw).hexdigest())
    except(OSError,ValueError,KeyError,TypeError,AttributeError)as error:
        observation['status']='unproven'
        observation['issues'].append({'code':'durable_preworker_clock_pair_unproven',
            'error_type':type(error).__name__,'message':str(error)[:256]})
    return observation


def _verify_foundation_gate(ref,phase,preflight,configs,pins,protocol):
    """Compose raw closed report/audit/telemetry; caller booleans alone never qualify."""
    require(phase=='qualification','foundation is only the separately closed public qualification')
    gate=pinned_item(ref);n=FOUNDATION_COUNTS[phase];cfg=configs[phase];cp=preflight['stage_configs'][phase]
    require(gate.get('schema')==GATE_SCHEMA and gate.get('status')=='PASS'and gate.get('cohort_id')==FOUNDATION_COHORT and gate.get('phase')==phase and gate.get('config')==cp,'wrong or missing own current phase qualification')
    require(gate.get('source_pins_sha256')==preflight['source_pins']['sha256']and gate.get('source_pins_canonical_sha256')==canonical(pins)and gate.get('planned')==gate.get('started')==gate.get('valid_quality_results')==n and all(gate.get(k)==0 for k in('infra_invalid','unknown','unstarted','retries_or_replacements'))and gate.get('native_gate_bypassed')is False,'incomplete/unsafe/retried phase cannot unlock')
    report=pinned_item(gate['strict_report']);audit=pinned_item(gate['independent_audit']);absence=pinned_item(gate['absence']);launch=pinned_item(gate['launch'])
    require(report.get('stage')==cfg['stage']and report.get('terminal_status')=='finished'and report.get('request_and_plan_seals_valid')is True and report.get('assigned_count')==report.get('mapped_count')==n and report.get('issues')==[],'actual strict single-stage report is not closed/valid')
    require(audit.get('schema')==AUDIT_SCHEMA and audit.get('status')=='PASS'and audit.get('issues')==[]and audit.get('cohort_id')==FOUNDATION_COHORT and audit.get('phase')==phase and audit.get('config_sha256')==cp['sha256']and audit.get('source_pins_sha256')==preflight['source_pins']['sha256']and audit.get('source_pins_canonical_sha256')==canonical(pins)and audit.get('strict_report_sha256')==gate['strict_report']['sha256']and audit.get('absence_sha256')==gate['absence']['sha256']and audit.get('launch_sha256')==gate['launch']['sha256']and audit.get('planned')==audit.get('actual_started')==audit.get('valid_quality_results')==n and all(audit.get(k)==0 for k in('infra_invalid','unknown','unstarted')),'independent audit must bind exact same closed report/counts/IDs/source')
    require(audit.get('audit_source_sha256')==pins.get(FOUNDATION_CAMPAIGN+'/audit-preparation-001/audit_closed.py') and audit.get('expected_metadata_sha256')==pins.get(FOUNDATION_CAMPAIGN+'/audit-preparation-001/expected-metadata.json'),'own FIRST auditor/expected metadata are not frozen')
    require(absence.get('schema')==ABSENCE_SCHEMA and absence.get('status')=='PASS'and absence.get('cohort_id')==FOUNDATION_COHORT and absence.get('phase')==phase and absence.get('all_owned_absent')is True and absence.get('source_pins_unchanged')is True and absence.get('implementation_manifest_unchanged')is True and absence.get('source_pins_canonical_sha256')==canonical(pins)and absence.get('launch_record_sha256')==gate['launch']['sha256']and launch.get('cohort_id')==FOUNDATION_COHORT and launch.get('phase')==phase and launch.get('config_sha256')==cp['sha256']and launch.get('source_pins_sha256')==preflight['source_pins']['sha256']and launch.get('replacement_or_retry')is False,'own current source/config/launch/absence join missing')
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
        if phase=='screen':require({k:sem.get(k)for k in protocol['original_benchmark']['fixed_evaluation_semantic_commitment']}==protocol['original_benchmark']['fixed_evaluation_semantic_commitment'],'originalfixed5 changed')
        commitment=plan['task_commitments'][q['scenario_id']+'/'+q['task_id']]
        require(commitment=={'projection_sha256':pv.get('scenario_content_sha256'),'catalog_sha256':pv.get('catalog_sha256')},'public/original own sealed task plan differs')
        if phase=='screen':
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
    clock=_foundation_closed_clock_witness(launch,cfg)
    require(clock.get('status')=='verified' and absence.get('resources_sha256')==clock['resources_sha256'] and gate.get('wall_clock_observation',{}).get('status')=='verified' and gate['wall_clock_observation'].get('resources_sha256')==clock['resources_sha256'] and audit.get('wall_clock_observation',{}).get('status')=='verified' and audit['wall_clock_observation'].get('resources_sha256')==clock['resources_sha256'] and audit['wall_clock_observation'].get('policy')==CLOCK_POLICY_REF,'wall-clock continuity/whole-stage terminal coverage unproven; no quality promotion')
    if phase=='screen':
        none=sum(r['target_pass']is True for q,r in zip(cfg['cells'],rows)if q['arm']=='none');v2=sum(r['target_pass']is True for q,r in zip(cfg['cells'],rows)if q['arm']=='matched')
        require(v2==3 and type(gate.get('v2_target_passes'))is int and gate['v2_target_passes']==v2 and type(gate.get('none_target_passes'))is int and gate['none_target_passes']==none and type(gate.get('actual_target_gain'))is int and gate['actual_target_gain']==v2-none and gate.get('stability_screen_pass')is True and gate.get('relative_gain_required')is False,'confirm requires ownfreshpositive3/3safe proof; actualgain retained but not a stabilitygate')
    return ids


def require_released_native_window(pre,pins):
    ref=pre['prior_native_window_closure'];path='artifacts/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001/cohort-closure-001.json'
    require(type(ref)is dict and set(ref)=={'path','sha256'}and ref['path']==path and hexsha(ref['sha256'])and pins.get(path)==ref['sha256'],'actual wholeclosed Codex668 window reference required before activation')
    closure=pinned_item(ref)
    require(closure.get('cohort_id')=='codex-derived-laws-readers-development-20261114-001'and type(closure.get('status'))is str and closure['status'].startswith('CLOSED_')
        and closure.get('closed')is closure.get('all_owned_absent')is closure.get('source_pins_unchanged')is True,
        'prior Codex window must be wholeclosed/ownedabsent/finalsourceunchanged; unactivated controls need no gates')
    source=closure.get('source_pins')
    require(type(source)is dict and set(source)=={'path','sha256'}and source['path']=='artifacts/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001/source-pins-001.json'
        and source['sha256']=='ba09690e84b504fdc1a8dee93c2e460a509cf29b93eb93e3189511f19f1ac0e7'and pins.get(source['path'])==source['sha256'],'prior Codex actual source reference must be frozen')
    actual=pinned_item(source)
    require(type(actual)is dict and len(actual)==668 and type(closure.get('source_pin_count'))is int and closure['source_pin_count']==668 and canonical(actual)=='c1bf984858ba0afb9730a3a6e5f3abcaf543e009fdae5021975edd9f864fff1b','prior668 source identity differs')
    require(closure.get('all_clock_observations_verified')is True,'prior actual closed phases need clock proof; unactivated phases are not invented')



def require_fresh_stage(phase,output,record_root,*,output_must_be_new=True,reservation_exists=False):
    """The existing fixed phase freshness checks, factored for bounded testing."""
    require(phase in COUNTS,'unknown finite NONE phase')
    if output_must_be_new:require(not output.exists(),'output exists; no retry')
    if record_root.exists():require(record_root.is_dir()and {p.name for p in record_root.iterdir()}.issubset({k+'-001'for k in COUNTS}),'unknown cohort reservation')
    if not reservation_exists:require(not(record_root/(phase+'-001')).exists(),'phase already reserved; no retry')
    if phase=='screen':require(not(record_root/'confirm-001').exists()and not inside(CAMPAIGN+'/confirm-001',existing=False).exists(),'confirm already reserved')

def verify_preflight(config_path,config_sha,preflight_path,preflight_sha,source_path,source_sha,*,output_must_be_new=True,reservation_exists=False):
    pre=pinned_item({'path':preflight_path,'sha256':preflight_sha},cohort=True)
    return verify_preflight_value(pre,config_path,config_sha,source_path,source_sha,output_must_be_new=output_must_be_new,reservation_exists=reservation_exists)

def verify_preflight_value(pre,config_path,config_sha,source_path,source_sha,*,output_must_be_new=True,reservation_exists=False):
    require(pre.get('schema')==PREFLIGHT_SCHEMA and pre.get('status')=='PASS'and pre.get('cohort_id')==COHORT and pre.get('development_only')is True and pre.get('held_out_admitted')is False and pre.get('retention_admitted')is False and pre.get('source_writer_admitted')is False and pre.get('historical_results_pooled')is False and pre.get('native_gate_policy')=='existing_unmodified_gates_required_no_bypass','root-frozen finite reader preflight required')
    require(pre.get('execution_limits')==LIMITS and pre.get('expected_wire')=={'model':'claude-sonnet-5','parameters':PARAMS}and pre.get('expected_image_content_id')==IMAGE and pre.get('initial_admitted_cells_max')==3 and pre.get('registered_total_cells')==8,'fixedscope budget/initialpermission differs')
    s=pre['source_pins'];require(s.get('path')==source_path and s.get('sha256')==source_sha,'source args differ')
    pins=read_pinned(source_path,source_sha);require(type(pins)is dict and s.get('pin_count')==len(pins)and canonical(pins)==s.get('canonical_sha256')and all(hexsha(h)and sha(inside(p))==h for p,h in pins.items()),'source inventory/bytes changed')
    require(implementation_manifest()==pre['implementation_manifest'],'selected implementation differs')
    full={p.relative_to(ROOT).as_posix()for base in('src/agent_memory_lab','tools/rsi_memory_study')for p in(ROOT/base).rglob('*.py')}
    require(full.issubset(pins),'full current src/rsi Python inventory missing')
    for key in('launcher','close_reader','support','observer'):
        item=pre[key];require(type(item)is dict and set(item)=={'path','sha256'}and pins.get(item['path'])==item['sha256']==sha(inside(item['path'])),'orchestration/helper changed')
    require_released_native_window(pre,pins)
    require(pre['support']=={'path':str(Path(__file__).resolve().relative_to(ROOT)),'sha256':sha(Path(__file__))},'support identity changed')
    auditor={CAMPAIGN+'/audit-preparation-001/'+name for name in AUDITOR_NAMES}
    require(type(pre.get('audit_preparation_pins'))is dict and set(pre['audit_preparation_pins'])==auditor and all(pins.get(path)==digest==sha(inside(path)) for path,digest in pre['audit_preparation_pins'].items()),'all eight NONE FIRST audit files must be frozen')
    closed_helper=PLAN+'/closed_metadata.py'
    require(pins.get(closed_helper)==sha(inside(closed_helper)),'closed metadata helper must be frozen')
    require(pre['observer']==CLOCK_OBSERVER_REF and pre.get('wall_clock_policy')==CLOCK_POLICY_REF and all(pins.get(ref['path'])==ref['sha256']==sha(inside(ref['path'])) for ref in (CLOCK_OBSERVER_REF,CLOCK_POLICY_REF)),'exact wall-clock observer and policy must be frozen')
    require(type(pre['helper_pins'])is dict and set(pre['helper_pins'])==set(HELPERS)and all(pins.get(p)==h==sha(inside(p))for p,h in pre['helper_pins'].items()),'default/new reader archive helpers missing')
    required=pre['required_json_pins'];require(required.get(LOCK['path'])==LOCK['sha256']and required.get(DESCRIPTOR['path'])==DESCRIPTOR['sha256']and 'src/agent_memory_lab/cli/core_v1_batch_1.runtime-lock.json'in required and all(pins.get(p)==h==sha(inside(p))for p,h in required.items()),'original image/sourcepool/runtime lock not frozen')
    freeze=pinned_item(pre['code_freeze'],cohort=True);require(freeze.get('status')=='FROZEN'and freeze.get('cohort_id')==COHORT and freeze.get('source_pins')==s and freeze.get('implementation_manifest')==pre['implementation_manifest'],'codefreeze/source/preflight join missing')
    protocol=pinned_item(pre['protocol']);require(pre['protocol']=={'path':PLAN+'/protocol.json','sha256':PROTOCOL_SHA}and pins.get(PLAN+'/protocol.json')==PROTOCOL_SHA and protocol.get('cohort_id')==COHORT and protocol.get('campaign')==CAMPAIGN and protocol.get('registered_total_cells')==8 and protocol.get('initial_admitted_cells_max')==3 and protocol.get('historical_results_pooled')is False and protocol.get('held_out_admitted')is False,'exact prospective protocol required')
    configs={};require(set(pre['stage_configs'])==set(COUNTS),'exact two NONE phase configs required')
    for phase,ref in pre['stage_configs'].items():
        require(ref=={'path':PLAN+'/'+phase+'-001.json','sha256':CONFIG_SHA[phase]}and pins.get(ref['path'])==ref['sha256']==pre['config_pins'].get(ref['path']),'config reference/sourcepin differs')
        cfg=pinned_item(ref);verify_config(cfg,phase);configs[phase]=cfg
    phase=next((k for k in COUNTS if pre['stage_configs'][k]=={'path':config_path,'sha256':config_sha}),None);require(phase is not None,'selected config not predeclared')
    require(pre.get('phase')==phase,'preflight does not admit selected phase')
    prereq=pre.get('prerequisites');expected=set()if phase=='screen'else{'screen'}
    require(type(prereq)is dict and set(prereq)==expected,'dependent phase gates missing/extra')
    previous=[verify_foundational_qualification(pre,pins,protocol)]
    for lane in('screen',):
        if lane in prereq:
            ids=verify_gate(prereq[lane],lane,pre,configs,pins,protocol)
            require(all(not(set(ids[k])&set(old[k]))for old in previous for k in ids),'predecessor logicalIDs reused')
            previous.append(ids)
    static_reader_guards()
    config=configs[phase];output=inside(config['output'],existing=False);record_root=inside(CAMPAIGN+'/launch-records',existing=False)
    require_fresh_stage(phase,output,record_root,output_must_be_new=output_must_be_new,reservation_exists=reservation_exists)
    return pre,config,output,phase
