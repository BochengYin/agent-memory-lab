"""Launch one prospectively frozen finite reader stage; verify-only starts nothing."""
import sys
sys.dont_write_bytecode=True
from pathlib import Path
import argparse,datetime,json,os,subprocess,time
from claude_lesson_stage_support import ROOT,COHORT,CAMPAIGN,require,sha,inside,fsync_directory,write_new,verify_preflight


def main():
    parser=argparse.ArgumentParser()
    for key in('config','config-sha256','preflight','preflight-sha256','source-pins','source-pins-sha256'):parser.add_argument('--'+key,required=True)
    parser.add_argument('--verify-only',action='store_true');args=parser.parse_args()
    pre,config,output,phase=verify_preflight(args.config,args.config_sha256,args.preflight,args.preflight_sha256,args.source_pins,args.source_pins_sha256)
    require(pre['launcher']=={'path':str(Path(__file__).resolve().relative_to(ROOT)),'sha256':sha(Path(__file__))},'launcher identity changed')
    if args.verify_only:
        print(json.dumps({'status':'CONFIG_SOURCE_GATES_VERIFIED_ONLY','phase':phase,'config_sha256':args.config_sha256,'planned_cells':len(config['cells']),'native_gate':'NOT_EXECUTED_EXISTING_IMAGE_OAUTH_PROFILE_TASK_GATES_REQUIRED','processes_started':0,'files_created':0}));return
    ledger=inside(CAMPAIGN+'/launch-records',existing=False);ledger.mkdir(exist_ok=True);fsync_directory(ledger.parent)
    record_dir=ledger/(phase+'-001');record_dir.mkdir(exist_ok=False);fsync_directory(ledger)
    reservation={'schema':'rsi-memory-v1.claude-lesson-stage-launch-reservation/v1','status':'RESERVED_NO_RETRY_NO_REPLACEMENT','cohort_id':COHORT,'phase':phase,'recorded_at_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'recorded_at_monotonic_seconds':time.monotonic(),'config':args.config,'config_sha256':args.config_sha256,'preflight':args.preflight,'preflight_sha256':args.preflight_sha256,'source_pins':args.source_pins,'source_pins_sha256':args.source_pins_sha256,'stage':config['stage'],'stage_root':config['output'],'planned_cells':len(config['cells']),'launcher_sha256':sha(Path(__file__)),'close_reader':pre['close_reader'],'observer':pre['observer'],'wall_clock_policy':pre['wall_clock_policy'],'replacement_or_retry':False,'native_gate_policy':'existing_unmodified_gates_required_no_bypass','observer_scope':'Same owned resource observer adds UTC/monotonic pairs every20seconds, at most480samples; timing must cover exactclosedterminal and pass the frozen wallclock policy; absence remains a separate proof.','budget_scope':'FreshNONE stability actualLOW3/neutralHIGH,9008001201004,targetattempt1,source2UNUSED,no source/capture; every actual/unknown/unstarted retained.'}
    write_new(record_dir/'reservation.json',reservation)  # Exclusive durable ledger BEFORE Popen.
    verify_preflight(args.config,args.config_sha256,args.preflight,args.preflight_sha256,args.source_pins,args.source_pins_sha256,reservation_exists=True)
    env=dict(os.environ)
    for key in('PYTHONOPTIMIZE','AML_RSI_NATIVE_WIRE','DOCKER_CONTEXT'):env.pop(key,None)
    env.update(PYTHONPATH='src:.',PYTHONDONTWRITEBYTECODE='1',DOCKER_HOST=f"unix://{Path.home() / '.docker/run/docker.sock'}")
    try:
        with(record_dir/'worker.log').open('xb')as log:
            worker=subprocess.Popen([str(ROOT/'.venv/bin/python'),'-m','tools.rsi_memory_study.run_stage',str(inside(args.config))],cwd=ROOT,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
    except OSError as error:
        write_new(record_dir/'worker-launch-failed.json',{'status':'NO_AUTOMATIC_RETRY','exception_type':type(error).__name__});raise
    write_new(record_dir/'worker-started.json',{'worker_pid':worker.pid})
    try:
        with(record_dir/'keepawake.log').open('xb')as log:
            keeper=subprocess.Popen(['/usr/bin/caffeinate','-i','-w',str(worker.pid)],cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        write_new(record_dir/'keepawake-started.json',{'worker_pid':worker.pid,'keepawake_pid':keeper.pid})
        with(record_dir/'observer.log').open('xb')as log:
            observer=subprocess.Popen([str(ROOT/'.venv/bin/python'),str(inside(pre['observer']['path'])),str(output),str(worker.pid),str(record_dir/'resources.jsonl')],cwd=ROOT,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        write_new(record_dir/'observer-started.json',{'worker_pid':worker.pid,'observer_pid':observer.pid})
    except OSError as error:
        write_new(record_dir/'supervision-launch-failed.json',{'status':'WORKER_ALREADY_OWNED_NO_AUTOMATIC_RETRY','worker_pid':worker.pid,'exception_type':type(error).__name__});raise
    started={**reservation,'schema':'rsi-memory-v1.claude-lesson-stage-started/v1','status':'STARTED','worker_pid':worker.pid,'keepawake_pid':keeper.pid,'observer_pid':observer.pid,'reservation_sha256':sha(record_dir/'reservation.json'),'record_dir':str(record_dir.relative_to(ROOT))}
    write_new(record_dir/'started.json',started)
    print(json.dumps({'status':'STARTED','phase':phase,'worker_pid':worker.pid,'keepawake_pid':keeper.pid,'observer_pid':observer.pid,'launch_record':str((record_dir/'started.json').relative_to(ROOT)),'launch_record_sha256':sha(record_dir/'started.json')}))

if __name__=='__main__':main()
