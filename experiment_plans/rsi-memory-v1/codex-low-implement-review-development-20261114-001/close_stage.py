"""Read only exact owned terminal PIDs and labels. No cleanup or actor launch."""
import argparse
import datetime
import json
import os
import re
import subprocess
from pathlib import Path
from plan_support import ROOT,COHORT,SCHEMAS,require,inside,read,read_ref,sha,verify,write_new,clock_observation


def query(argv,code,env=None):
 row={'argv':argv,'absent':False}
 try:
  r=subprocess.run(argv,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=20,env=env);require(len(r.stdout.encode())+len(r.stderr.encode())<=65536,'query output too large');row.update(exit_code=r.returncode,stdout=r.stdout,stderr=r.stderr,absent=r.returncode==code and not r.stdout.strip() and not r.stderr.strip())
 except (OSError,ValueError,subprocess.TimeoutExpired) as e:row['error_type']=type(e).__name__
 return row


def main():
 parser=argparse.ArgumentParser();parser.add_argument('--launch',required=True);parser.add_argument('--sha256',required=True);args=parser.parse_args();ref={'path':args.launch,'sha256':args.sha256};launch=read_ref(ref)
 require(launch.get('schema')==SCHEMAS['launch'] and launch.get('status')=='STARTED' and launch.get('cohort_id')==COHORT and launch.get('replacement_or_retry') is False,'wrong owned launch')
 pre,c,output,folder=verify(launch['preflight'],reserved=True,require_new_output=False)
 require(inside(args.launch).parent==folder and launch.get('config')==pre['config'] and launch.get('phase')==pre['phase'] and launch.get('stage_root')==c['output'] and sha(folder/'reservation.json')==launch.get('reservation_sha256'),'owned launch mismatch')
 require(pre['close_reader']=={'path':str(Path(__file__).relative_to(ROOT)),'sha256':sha(__file__)} and not (folder/'absence-pass.json').exists(),'close reader changed or already sealed')
 terminal=read(output/'terminal.json');cells=read(output/'cells.json') if (output/'cells.json').exists() else []
 require(terminal.get('status') in ('finished','stopped') and type(cells) is list and integer_count(terminal.get('recorded_cells'),len(cells)) and all(type(x) is dict and x.get('status')!='running' for x in cells),'whole stage not terminal')
 planned={q['cell_id'] for q in c['cells']};require(len(cells)<=len(planned) and len({x.get('cell_id') for x in cells})==len(cells) and all(x.get('cell_id') in planned and x.get('stage')==c['stage'] for x in cells),'unknown/repeated cell')
 if terminal['status']=='finished':require(integer_count(terminal.get('completed_cells'),len(planned)) and len(cells)==len(planned),'finished count mismatch')
 runs=[x['run_id'] for x in cells if x.get('run_id') is not None];require(len(runs)==len(set(runs)) and all(type(v) is str and re.fullmatch('mp2-[0-9a-f]{10}-[0-9a-f]{12}',v) for v in runs),'invalid owned run id')
 require(all(x.get('run_id') is not None or x.get('status') in ('not_started','source_unavailable') for x in cells),'started cell lacks owned identity')
 pids=[launch.get(k) for k in ('worker_pid','keepawake_pid','observer_pid')];require(all(type(v) is int and v>0 for v in pids) and len(set(pids))==3,'exact owned PIDs missing')
 owned=[{'kind':kind,'pid':pid,**query(['ps','-p',str(pid),'-o','pid=','-o','stat=','-o','comm='],1)} for kind,pid in zip(('worker','keepawake','observer'),pids)]
 env=dict(os.environ);env.pop('DOCKER_CONTEXT',None);env['DOCKER_HOST']=f"unix://{Path.home() / '.docker/run/docker.sock'}";queries=[]
 for run in runs:
  label='label=agent-memory-lab.production-run='+run
  for argv in (['docker','ps','-aq','--filter',label],['docker','network','ls','-q','--filter',label],['docker','volume','ls','-q','--filter',label]):queries.append({'run_id':run,**query(argv,0,env)})
 absent=all(x['absent'] for x in owned+queries);clock={'status':'unproven','resources_sha256':None}
 try:clock=clock_observation(args.launch,launch,terminal,pre,read_ref({k:pre['source_pins'][k] for k in ('path','sha256')}))
 except (OSError,ValueError,KeyError,TypeError,OverflowError) as e:clock['error_type']=type(e).__name__
 row={'schema':SCHEMAS['absence'],'cohort_id':COHORT,'phase':pre['phase'],'status':'PASS' if absent else 'NOT_YET_PROVEN','launch':ref,'source_pins':pre['source_pins'],'source_pins_canonical_sha256':pre['source_pins']['canonical_sha256'],'terminal_sha256':sha(output/'terminal.json'),'cells_sha256':sha(output/'cells.json') if (output/'cells.json').exists() else None,'run_ids':runs,'owned_pids':owned,'queries':queries,'all_owned_absent':absent,'source_pins_unchanged':True,'no_cleanup_mutations':True,'no_actor_provider_started':True,'resources_sha256':clock.get('resources_sha256'),'wall_clock_observation':clock,'recorded_at_utc':datetime.datetime.now(datetime.timezone.utc).isoformat()}
 fd=os.open(folder/'absence-observations.jsonl',os.O_WRONLY|os.O_CREAT|os.O_APPEND|os.O_NOFOLLOW,0o600)
 try:os.write(fd,(json.dumps(row,sort_keys=True)+'\n').encode());os.fsync(fd)
 finally:os.close(fd)
 if absent:verify(launch['preflight'],reserved=True,require_new_output=False);result=write_new(folder/'absence-pass.json',row)
 else:result=None
 print(json.dumps({'status':row['status'],'owned_pids':len(owned),'run_ids':len(runs),'queries':len(queries),'absence':result,'clock':clock.get('status')},sort_keys=True))


def integer_count(value,count):return type(value) is int and value==count
if __name__=='__main__':main()
