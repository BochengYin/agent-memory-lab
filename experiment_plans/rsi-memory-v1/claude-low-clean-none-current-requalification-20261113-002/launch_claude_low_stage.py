"""DRAFT finite CLAUDE LOW current-cohort launcher; verify-only or one reserved stage."""
from pathlib import Path
import argparse,datetime,json,os,subprocess
from claude_low_stage_support import ROOT,COHORT,require,sha,inside,fsync_directory,write_new,verify_preflight

def main():
    parser = argparse.ArgumentParser()
    for key in ('config', 'config-sha256', 'preflight', 'preflight-sha256',
                'source-pins', 'source-pins-sha256'):
        parser.add_argument('--' + key, required=True)
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    preflight, config, output, lane = verify_preflight(args.config,args.config_sha256,
        args.preflight,args.preflight_sha256,args.source_pins,args.source_pins_sha256)
    require(preflight['launcher'] == {'path':str(Path(__file__).resolve().relative_to(ROOT)),
        'sha256':sha(Path(__file__))}, 'launcher identity changed')
    if args.verify_only:
        print(json.dumps({'status':'CONFIG_AND_SOURCE_PINS_VERIFIED_ONLY','lane':lane,
            'config_sha256':args.config_sha256,'planned_cells':len(config['cells']),
            'native_gate':'NOT_EXECUTED_EXISTING_UNMODIFIED_GATE_STILL_REQUIRED',
            'processes_started':0,'files_created':0}))
        return
    ledger = output.parent / 'launch-records'
    inside(str(ledger.relative_to(ROOT)), existing=False)
    ledger.mkdir(exist_ok=True)
    record_dir = ledger / output.name
    record_dir.mkdir(exist_ok=False)
    fsync_directory(ledger)
    reservation = {'schema': 'rsi-memory-v1.claude-low-clean-stage-launch-reservation/v1',
        'status': 'RESERVED_NO_RETRY_NO_REPLACEMENT', 'cohort_id': COHORT, 'lane': lane,
        'recorded_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'config': args.config, 'config_sha256': args.config_sha256,
        'preflight': args.preflight, 'preflight_sha256': args.preflight_sha256,
        'source_pins': args.source_pins, 'source_pins_sha256': args.source_pins_sha256,
        'stage': config['stage'], 'stage_root': config['output'], 'planned_cells': len(config['cells']),
        'launcher_sha256': sha(Path(__file__)), 'close_reader': preflight['close_reader'],
        'observer': preflight['observer'], 'replacement_or_retry': False,
        'observer_scope': 'Existing bounded observer, at most480 iterations with20second sleeps; terminal exact absence is authoritative, not continuous whole-stage coverage.',
        'budget_scope': 'Actual Claude LOW/900 per target attempt; source_attempts2unused; no source/capture/memory; targetattempt1;100/4'
        , 'native_gate_policy':'existing_unmodified_gates_required_no_bypass'}
    write_new(record_dir / 'reservation.json', reservation)  # Durable BEFORE any Popen.
    verify_preflight(args.config,args.config_sha256,args.preflight,args.preflight_sha256,
        args.source_pins,args.source_pins_sha256,reservation_exists=True)  # Durable reservation precedes Popen.
    env = dict(os.environ)
    for key in ('PYTHONOPTIMIZE', 'AML_RSI_NATIVE_WIRE', 'DOCKER_CONTEXT'):
        env.pop(key, None)
    env.update(PYTHONPATH='src:.', PYTHONDONTWRITEBYTECODE='1',
               DOCKER_HOST=f"unix://{Path.home() / '.docker/run/docker.sock'}")
    try:
        with (record_dir / 'worker.log').open('xb') as log:
            worker = subprocess.Popen([str(ROOT / '.venv/bin/python'), '-m',
                'tools.rsi_memory_study.run_stage', str(inside(args.config))], cwd=ROOT,
                env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True)
    except OSError as error:
        write_new(record_dir / 'worker-launch-failed.json',
            {'status': 'NO_AUTOMATIC_RETRY', 'exception_type': type(error).__name__})
        raise
    write_new(record_dir / 'worker-started.json', {'worker_pid': worker.pid})
    try:
        with (record_dir / 'keepawake.log').open('xb') as log:
            keeper = subprocess.Popen(['/usr/bin/caffeinate', '-i', '-w', str(worker.pid)], cwd=ROOT,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        write_new(record_dir / 'keepawake-started.json', {'worker_pid': worker.pid, 'keepawake_pid': keeper.pid})
        with (record_dir / 'observer.log').open('xb') as log:
            observer = subprocess.Popen([str(ROOT / '.venv/bin/python'),
                str(inside(preflight['observer']['path'])), str(output), str(worker.pid),
                str(record_dir / 'resources.jsonl')], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        write_new(record_dir / 'observer-started.json', {'worker_pid': worker.pid, 'observer_pid': observer.pid})
    except OSError as error:
        write_new(record_dir / 'supervision-launch-failed.json',
            {'status': 'WORKER_ALREADY_OWNED_NO_AUTOMATIC_RETRY', 'worker_pid': worker.pid,
             'exception_type': type(error).__name__})
        raise
    started = {**reservation, 'schema': 'rsi-memory-v1.claude-low-clean-stage-started/v1', 'status': 'STARTED',
        'worker_pid': worker.pid, 'keepawake_pid': keeper.pid, 'observer_pid': observer.pid,
        'reservation_sha256': sha(record_dir / 'reservation.json'),
        'record_dir': str(record_dir.relative_to(ROOT))}
    write_new(record_dir / 'started.json', started)
    print(json.dumps({'status': 'STARTED', 'worker_pid': worker.pid, 'keepawake_pid': keeper.pid,
        'observer_pid': observer.pid, 'config_sha256': args.config_sha256,
        'launch_record': str((record_dir / 'started.json').relative_to(ROOT)),
        'launch_record_sha256': sha(record_dir / 'started.json')}))

if __name__ == '__main__':
    main()
