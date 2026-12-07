"""Exact owned reader-stage absence only; no cleanup or quality promotion."""
import sys
sys.dont_write_bytecode=True
from pathlib import Path
import argparse,datetime,hashlib,json,os,re,subprocess
from claude_lesson_stage_support import (ROOT,COHORT,require,sha,inside,read_pinned,
    implementation_manifest,canonical,fsync_directory,write_new,verify_preflight,closed_clock_witness)

def query(argv, *, timeout, env=None, absent_exit):
    result = {'argv': argv, 'exit_code': None, 'stdout': '', 'stderr': '', 'absent': False}
    try:
        completed = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                                   text=True, timeout=timeout, env=env)
        require(len(completed.stdout.encode()) + len(completed.stderr.encode()) <= 65536,
                'resource metadata exceeds bound')
        result.update(exit_code=completed.returncode, stdout=completed.stdout, stderr=completed.stderr,
            absent=completed.returncode == absent_exit and not completed.stdout.strip()
                   and not completed.stderr.strip())
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        result['error_type'] = type(error).__name__
    return result

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--launch-record', required=True)
    parser.add_argument('--launch-sha256', required=True)
    args = parser.parse_args()
    launch = read_pinned(args.launch_record, args.launch_sha256)
    require(launch.get('schema') == 'rsi-memory-v1.claude-lesson-stage-started/v1'
        and launch.get('status') == 'STARTED' and launch.get('replacement_or_retry') is False
        and launch.get('cohort_id') == COHORT, 'only exact owned current-cohort launch can close')
    require(launch['close_reader'] == {'path':str(Path(__file__).resolve().relative_to(ROOT)),
        'sha256':sha(Path(__file__))}, 'close reader changed')
    preflight,config,checked_output,phase = verify_preflight(launch['config'],launch['config_sha256'],
        launch['preflight'],launch['preflight_sha256'],launch['source_pins'],launch['source_pins_sha256'],
        output_must_be_new=False,reservation_exists=True)
    require(phase == launch['phase'] and config['stage'] == launch['stage']
        and config['output'] == launch['stage_root'] and launch['planned_cells'] == len(config['cells']), 'launch phase/config differs')
    pins = read_pinned(launch['source_pins'],launch['source_pins_sha256'])
    pins_canonical = canonical(pins)
    output = inside(launch['stage_root'], existing=False)
    record_dir = inside(launch['record_dir'], existing=False)
    require(record_dir == inside(args.launch_record).parent
        and sha(record_dir / 'reservation.json') == launch['reservation_sha256'], 'reservation differs')
    require(not (record_dir / 'absence-pass.json').exists(), 'absence PASS already sealed; refuse overwrite')
    terminal_path = output / 'terminal.json'
    require(terminal_path.is_file() and not terminal_path.is_symlink(), 'terminal record required')
    terminal = json.loads(terminal_path.read_bytes())
    require(terminal.get('status') in ('finished', 'stopped'), 'whole stage is not terminal')
    cells_path = output / 'cells.json'
    cells = json.loads(cells_path.read_bytes()) if cells_path.exists() else []
    require(not cells_path.is_symlink() and type(cells) is list and len(cells) <= launch['planned_cells']
        and all(type(row) is dict and row.get('status') != 'running' for row in cells)
        and terminal.get('recorded_cells') == len(cells), 'running/unknown cells prevent closure')
    planned_ids = {row['cell_id'] for row in config['cells']}
    require(len({row.get('cell_id') for row in cells}) == len(cells)
        and all(row.get('cell_id') in planned_ids and row.get('stage') == launch['stage'] for row in cells),
        'recorded cells differ from planned identities')
    require(all(row.get('run_id') is not None or row.get('status') in ('not_started', 'source_unavailable')
                for row in cells), 'a started cell has no resource identity')
    if terminal['status'] == 'finished':
        require(terminal.get('completed_cells') == len(cells) == launch['planned_cells'],
                'finished stage does not cover every planned cell')
    run_ids = [row['run_id'] for row in cells if row.get('run_id') is not None]
    require(all(type(run) is str and re.fullmatch(r'mp2-[0-9a-f]{10}-[0-9a-f]{12}', run) for run in run_ids)
        and len(run_ids) == len(set(run_ids)), 'invalid/duplicate started run identity')
    pids = [launch[key] for key in ('worker_pid', 'keepawake_pid', 'observer_pid')]
    require(all(type(pid) is int and pid > 0 for pid in pids) and len(set(pids)) == 3,
            'three distinct owned PIDs required')
    owned = []
    for kind, pid in zip(('worker', 'keepawake', 'observer'), pids):
        item = query(['ps', '-p', str(pid), '-o', 'pid=', '-o', 'stat=', '-o', 'comm='],
                     timeout=10, absent_exit=1)
        owned.append({'kind': kind, 'pid': pid, **item})
    env = dict(os.environ)
    env['DOCKER_HOST'] = f"unix://{Path.home() / '.docker/run/docker.sock'}"
    env.pop('DOCKER_CONTEXT', None)
    queries = []
    for run in run_ids:
        label = 'label=agent-memory-lab.production-run=' + run
        for argv in (['docker', 'ps', '-aq', '--filter', label],
                     ['docker', 'network', 'ls', '-q', '--filter', label],
                     ['docker', 'volume', 'ls', '-q', '--filter', label]):
            queries.append({'run_id': run, **query(argv, timeout=20, env=env, absent_exit=0)})
    try:
        unchanged = all(type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value)
                        and sha(inside(path)) == value for path, value in pins.items())
        implementation_unchanged = implementation_manifest() == preflight['implementation_manifest']
    except (OSError, ValueError):
        unchanged = implementation_unchanged = False
    all_absent = all(row['absent'] for row in owned + queries)
    clock = closed_clock_witness(launch,config)
    record = {'schema': 'rsi-memory-v1.claude-lesson-stage-owned-absence/v1',
        'recorded_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'cohort_id':COHORT,'phase':phase,
        'status': 'PASS' if all_absent and unchanged and implementation_unchanged else 'NOT_YET_PROVEN',
        'launch_record': args.launch_record, 'launch_record_sha256': args.launch_sha256,
        'config_sha256': launch['config_sha256'], 'terminal_status': terminal['status'],
        'terminal_sha256': sha(terminal_path), 'cells_sha256': sha(cells_path) if cells_path.exists() else None,
        'wall_clock_observation':clock,'resources_sha256':clock['resources_sha256'],
        'wall_clock_policy':preflight['wall_clock_policy'],
        'recorded_cells': len(cells), 'run_ids': run_ids, 'owned_pids': owned, 'queries': queries,
        'all_owned_absent': all_absent, 'source_pin_count': len(pins),
        'source_pins_canonical_sha256': pins_canonical, 'source_pins_unchanged': unchanged,
        'implementation_manifest_unchanged': implementation_unchanged,
        'no_cleanup_mutations': True, 'no_actor_provider_started': True,
        'scope': 'Exact owned worker/keeper/observer PIDs and production-run container/network/volume labels only; no payload or current-stage quality verdict inspected; the prospective current-cohort prerequisite gates is revalidated for confirm.'}
    fd = os.open(record_dir / 'absence-observations.jsonl', os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, (json.dumps(record, sort_keys=True, ensure_ascii=False) + '\n').encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    fsync_directory(record_dir)
    if record['status'] == 'PASS':
        write_new(record_dir / 'absence-pass.json', record)
    print(json.dumps({'status': record['status'], 'owned_pids': len(owned),
        'started_run_ids': len(run_ids), 'resource_queries': len(queries),
        'source_pins_unchanged': unchanged, 'implementation_manifest_unchanged': implementation_unchanged,
        'wall_clock_status':clock['status'],
        'pass_path': str((record_dir / 'absence-pass.json').relative_to(ROOT)) if record['status'] == 'PASS' else None,
        'pass_sha256': sha(record_dir / 'absence-pass.json') if record['status'] == 'PASS' else None}))

if __name__ == '__main__':
    main()
