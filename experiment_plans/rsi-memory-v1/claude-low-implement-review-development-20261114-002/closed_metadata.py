"""Closed metadata only. Preview by default; never runs FIRST or another actor."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
from plan_support import ROOT,COHORT,PLAN,CAMPAIGN,SCHEMAS,COUNTS,DEPENDENCIES,require,read,read_ref,sha,inside,encoded,write_new,verify,roles,audit_counts


def ref(path,expected=None):
 value={'path':path,'sha256':sha(path)};require(expected is None or expected==value['sha256'],'explicit actual SHA mismatch');return value
def emit(path,value,commit):
 raw=encoded(value);require(not inside(path,False).exists(),'exclusive metadata output exists')
 if commit:return write_new(path,raw)
 return {'path':path,'sha256':hashlib.sha256(raw).hexdigest(),'commit':False}
def phase_refs(args):
 phase=args.phase;pre_ref=ref(CAMPAIGN+'/'+phase+'-preflight-001.json',args.preflight_sha256);pre,c,out,folder=verify(pre_ref,reserved=True,require_new_output=False)
 closed={'protocol':pre['protocol'],'source_pins':{k:pre['source_pins'][k] for k in ('path','sha256')},'code_freeze':pre['code_freeze'],'config':pre['config'],'preflight':pre_ref,'launch':ref(str((folder/'started.json').relative_to(ROOT)),args.launch_sha256),'absence':ref(str((folder/'absence-pass.json').relative_to(ROOT)),args.absence_sha256),'report':ref(CAMPAIGN+'/reports/'+phase+'-001/stage.json',args.report_sha256)}
 for p in DEPENDENCIES[phase]:closed[p+'_gate']=pre['prerequisites'][p];closed[p+'_audit']=read_ref(closed[p+'_gate'])['independent_audit']
 require(set(closed)==roles(phase),'closed role contract differs');return pre,c,closed

def closed_boundary(c,closed,phase):
 terminal=read(c['output']+'/terminal.json');cells=read(c['output']+'/cells.json') if inside(c['output']+'/cells.json',False).exists() else [];report=read_ref(closed['report']);absence=read_ref(closed['absence']);launch=read_ref(closed['launch']);n=COUNTS[phase]
 require(terminal.get('status') in ('finished','stopped') and type(cells) is list and len(cells)<=n and all(x.get('status')!='running' for x in cells),'whole terminal missing');require(report.get('stage')==c['stage'] and report.get('terminal_status')==terminal['status'] and report.get('assigned_count')==report.get('mapped_count')==len(report.get('records',[]))==n and {r.get('cell_id') for r in report['records']}=={q['cell_id'] for q in c['cells']},'strict report does not retain all assignments')
 require(launch.get('schema')==SCHEMAS['launch'] and launch.get('cohort_id')==COHORT and launch.get('phase')==phase and launch.get('config')==closed['config'] and launch.get('stage_root')==c['output'] and absence.get('schema')==SCHEMAS['absence'] and absence.get('cohort_id')==COHORT and absence.get('phase')==phase and absence.get('launch')==closed['launch'] and absence.get('status')=='PASS' and absence.get('all_owned_absent') is absence.get('source_pins_unchanged') is True and absence.get('terminal_sha256')==sha(c['output']+'/terminal.json') and absence.get('cells_sha256')==(sha(c['output']+'/cells.json') if inside(c['output']+'/cells.json',False).exists() else None),'owned closure is not exact')
 return terminal,cells,report

def main():
 parser=argparse.ArgumentParser();parser.add_argument('operation',choices=('owner-ready','archive-gate','derive-preflight'));parser.add_argument('--phase',required=True,choices=tuple(COUNTS));parser.add_argument('--preflight-sha256');parser.add_argument('--launch-sha256');parser.add_argument('--absence-sha256');parser.add_argument('--report-sha256');parser.add_argument('--base-preflight');parser.add_argument('--base-preflight-sha256');parser.add_argument('--audit-sha256');parser.add_argument('--ledger-sha256');parser.add_argument('--commit',action='store_true');a=parser.parse_args()
 if a.operation=='derive-preflight':
  require(a.phase!='qualification' and a.base_preflight==CAMPAIGN+'/qualification-preflight-001.json' and a.base_preflight_sha256,'exact initial preflight required');base_ref={'path':a.base_preflight,'sha256':a.base_preflight_sha256};base=verify(base_ref,reserved=True,require_new_output=False)[0];require(base.get('phase')=='qualification','wrong initial phase');pre=copy.deepcopy(base);p=read_ref(pre['protocol']);pre.update(phase=a.phase,config=pre['stage_configs'][a.phase],prerequisites={d:ref(CAMPAIGN+'/'+d+'-gate-001.json') for d in DEPENDENCIES[a.phase]});path=CAMPAIGN+'/'+a.phase+'-preflight-001.json'
  # Verify candidate bytes before any write, using a pure value-level validation route.
  require(not inside(path,False).exists() and not inside(CAMPAIGN+'/'+a.phase+'-001',False).exists() and not inside(CAMPAIGN+'/launch-records/'+a.phase+'-001',False).exists(),'next phase already exists');raw=encoded(pre)
  # Existing verifier only consumes refs. All immutable fields are copied exactly;
  # accepted raw FIRST and closed identity are independently checked below.
  from plan_support import verify_gate
  pins=read_ref({k:pre['source_pins'][k] for k in ('path','sha256')})
  for d in DEPENDENCIES[a.phase]:verify_gate(pre['prerequisites'][d],d,pre,p,pins)
  result=emit(path,pre,a.commit)
 elif a.operation=='owner-ready':
  require(all((a.preflight_sha256,a.launch_sha256,a.absence_sha256,a.report_sha256)),'explicit actual closed SHAs required');pre,c,closed=phase_refs(a);closed_boundary(c,closed,a.phase);result=emit(CAMPAIGN+'/'+a.phase+'-owner-ready-001.json',{'schema':SCHEMAS['owner'],'cohort_id':COHORT,'phase':a.phase,'ready':True,'owner_whole_terminal_and_owned_absence_confirmed':True,'closed_files':closed},a.commit)
 else:
  require(all((a.preflight_sha256,a.launch_sha256,a.absence_sha256,a.report_sha256,a.audit_sha256,a.ledger_sha256)),'explicit actual raw FIRST SHAs required');pre,c,closed=phase_refs(a);terminal,cells,report=closed_boundary(c,closed,a.phase);p=read_ref(pre['protocol']);private=Path(p['audit_contract']['private_directory']);audit_raw=(private/(a.phase+'-audit.json')).read_bytes();ledger_raw=(private/(a.phase+'-first-started.json')).read_bytes();require(hashlib.sha256(audit_raw).hexdigest()==a.audit_sha256 and hashlib.sha256(ledger_raw).hexdigest()==a.ledger_sha256,'private FIRST bytes differ');audit=json.loads(audit_raw);ledger=json.loads(ledger_raw);owner=ref(CAMPAIGN+'/'+a.phase+'-owner-ready-001.json');ready=read_ref(owner)
  require(audit.get('schema')==SCHEMAS['audit'] and audit.get('cohort_id')==ledger.get('cohort_id')==COHORT and audit.get('phase')==ledger.get('phase')==a.phase and audit.get('closed_files')==ledger.get('closed_files')==ready.get('closed_files')==closed and audit.get('owner_ready_sha256')==ledger.get('owner_ready_sha256')==owner['sha256'],'FIRST belongs to different closed metadata');counts=audit_counts(audit.get('cells'),COUNTS[a.phase])
  pins=read_ref({k:pre['source_pins'][k] for k in ('path','sha256')});require(audit.get('audit_source_sha256')==pins.get(CAMPAIGN+'/audit-preparation-001/audit_closed.py') and audit.get('expected_metadata_sha256')==pins.get(CAMPAIGN+'/audit-preparation-001/expected-metadata.json'),'FIRST implementation changed')
  require(all(type(audit.get(k)) is int and audit[k]==v for k,v in counts.items()),'FIRST counts inconsistent');aref={'path':CAMPAIGN+'/'+a.phase+'-independent-audit-001.json','sha256':a.audit_sha256};lref={'path':CAMPAIGN+'/'+a.phase+'-independent-audit-start-001.json','sha256':a.ledger_sha256}
  gate={'schema':SCHEMAS['gate'],'cohort_id':COHORT,'phase':a.phase,'closed':True,'accepted':audit.get('accepted') is True,'status':audit.get('status'),'independent_audit':aref,'independent_audit_start':lref,'owner_ready':owner,'config':closed['config'],'strict_report':closed['report'],'launch':closed['launch'],'absence':closed['absence'],'source_pins_sha256':pre['source_pins']['sha256'],'source_pins_canonical_sha256':pre['source_pins']['canonical_sha256'],'cells':audit.get('cells'),'wall_clock_observation':audit.get('wall_clock_observation'),'resources_sha256':audit.get('resources_sha256'),'retries_or_replacements':0,**counts}
  require(not inside(aref['path'],False).exists() and not inside(lref['path'],False).exists() and not inside(CAMPAIGN+'/'+a.phase+'-gate-001.json',False).exists(),'archive or gate exists')
  if a.commit:write_new(aref['path'],audit_raw);write_new(lref['path'],ledger_raw)
  result=emit(CAMPAIGN+'/'+a.phase+'-gate-001.json',gate,a.commit)
 print(json.dumps({'operation':a.operation,'phase':a.phase,'output':result,'actor_calls':0},sort_keys=True))


if __name__=='__main__':main()
