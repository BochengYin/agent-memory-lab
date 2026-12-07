"""Finite explicit launcher; --verify-only performs no writes or process calls."""
import argparse
import datetime
import os
from pathlib import Path
import subprocess
import time
from plan_support import ROOT,COHORT,CAMPAIGN,SCHEMAS,verify,inside,sha,write_new,fsync_directory


def main():
 parser=argparse.ArgumentParser();parser.add_argument('--preflight',required=True);parser.add_argument('--sha256',required=True);parser.add_argument('--verify-only',action='store_true');args=parser.parse_args();ref={'path':args.preflight,'sha256':args.sha256}
 pre,c,output,folder=verify(ref)
 if args.verify_only:
  print('{"status":"VERIFIED_ONLY","files_created":0,"processes_started":0}');return
 folder.parent.mkdir(exist_ok=True);folder.mkdir(exist_ok=False);fsync_directory(folder.parent)
 reservation={'schema':SCHEMAS['launch'],'status':'RESERVED_NO_RETRY','cohort_id':COHORT,'phase':pre['phase'],'recorded_at_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'recorded_at_monotonic_seconds':time.monotonic(),'preflight':ref,'config':pre['config'],'source_pins':pre['source_pins'],'stage':c['stage'],'stage_root':c['output'],'planned_cells':len(c['cells']),'close_reader':pre['close_reader'],'observer':pre['observer'],'replacement_or_retry':False}
 write_new(folder/'reservation.json',reservation);verify(ref,reserved=True)
 env=dict(os.environ)
 for k in ('PYTHONOPTIMIZE','AML_RSI_NATIVE_WIRE','DOCKER_CONTEXT'):env.pop(k,None)
 env.update(PYTHONPATH='src:.',PYTHONDONTWRITEBYTECODE='1',DOCKER_HOST=f"unix://{Path.home() / '.docker/run/docker.sock'}")
 # Keep the literal venv path: resolving it selects a different site-packages tree.
 python=str(ROOT/'.venv/bin/python')
 with (folder/'worker.log').open('xb') as log:worker=subprocess.Popen([python,'-B','-m','tools.rsi_memory_study.run_stage',str(inside(pre['config']['path']))],cwd=ROOT,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
 write_new(folder/'worker-started.json',{'worker_pid':worker.pid})
 with (folder/'keepawake.log').open('xb') as log:keeper=subprocess.Popen(['/usr/bin/caffeinate','-i','-w',str(worker.pid)],cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
 write_new(folder/'keepawake-started.json',{'keepawake_pid':keeper.pid})
 with (folder/'observer.log').open('xb') as log:observer=subprocess.Popen([python,'-B',str(inside(pre['observer']['path'])),str(output),str(worker.pid),str(folder/'resources.jsonl')],cwd=ROOT,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
 write_new(folder/'observer-started.json',{'observer_pid':observer.pid})
 result=write_new(folder/'started.json',{**reservation,'status':'STARTED','worker_pid':worker.pid,'keepawake_pid':keeper.pid,'observer_pid':observer.pid,'reservation_sha256':sha(folder/'reservation.json')})
 print(__import__('json').dumps({'status':'STARTED','phase':pre['phase'],'launch':result,'worker_pid':worker.pid,'keepawake_pid':keeper.pid,'observer_pid':observer.pid},sort_keys=True))


if __name__=='__main__':main()
