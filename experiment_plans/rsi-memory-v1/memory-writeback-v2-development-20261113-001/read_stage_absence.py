"""Read terminal owned-resource absence only; never clean up or launch actors."""
from pathlib import Path
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess

ROOT = Path(__file__).resolve().parents[3]

def require(value, message):
    if not value:
        raise ValueError(message)

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def inside(relative, *, existing=True):
    require(type(relative) is str and relative and not Path(relative).is_absolute()
        and Path(relative).as_posix() == relative and '..' not in Path(relative).parts,
        'unsafe relative path')
    path = ROOT / relative
    require(path.resolve().is_relative_to(ROOT), 'path escapes project')
    for current in (path, *path.parents):
        if current == ROOT:
            break
        require(not current.is_symlink(), 'symlink in owned path')
    if existing:
        require(path.is_file() and path.stat().st_size <= 16777216, 'bounded file required')
    return path

def read_pinned(relative, digest):
    require(type(digest) is str and re.fullmatch(r'[0-9a-f]{64}', digest), 'invalid hash')
    path = inside(relative)
    require(sha(path) == digest, 'pinned metadata changed')
    return json.loads(path.read_bytes())

def implementation_manifest():
    package = ROOT / 'src/agent_memory_lab'
    files = set((package / 'experiment_orchestrator').glob('memory_probe*.py'))
    files.update((package / 'experiment_orchestrator').glob('pandas_*.py'))
    files.update(package / name for name in (
        'execution/learning_production_source.py', 'implementations/execution/docker.py',
        'implementations/execution/production_docker.py', 'models/learning_production.py',
        'implementations/agents/codex/learning_declared_gateway.py',
        'implementations/agents/claude_code/learning_declared_gateway.py'))
    return {'schema_version': 'memory-probe-local-implementation-v1',
        'scope': 'Selected local Python modules; not canonical learning-v1 admission.',
        'source_archive': 'implementation-source',
        'files': {p.relative_to(package).as_posix(): sha(p) for p in sorted(files)}}

def encoded(record):
    return (json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2,
                       allow_nan=False) + '\n').encode()

def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def write_new(path, record):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb', closefd=False) as stream:
            stream.write(encoded(record)); stream.flush(); os.fsync(fd)
    finally:
        os.close(fd)
    fsync_directory(path.parent)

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
    require(launch.get('schema') == 'rsi-memory-v1.v2-stage-started/v1'
        and launch.get('status') == 'STARTED' and launch.get('replacement_or_retry') is False,
        'only a fully recorded owned launch can be closed')
    require(launch['close_reader'] == {'path': str(Path(__file__).resolve().relative_to(ROOT)),
                                      'sha256': sha(Path(__file__))}, 'close reader changed')
    preflight = read_pinned(launch['preflight'], launch['preflight_sha256'])
    require(preflight.get('schema') == 'rsi-memory-v1.v2-stage-preflight/v1'
        and preflight.get('status') == 'PASS' and preflight.get('development_only') is True
        and preflight.get('held_out_admitted') is False, 'unadmitted preflight')
    require(preflight['source_pins']['path'] == launch['source_pins']
        and preflight['source_pins']['sha256'] == launch['source_pins_sha256'], 'source pins differ')
    pins = read_pinned(launch['source_pins'], launch['source_pins_sha256'])
    canonical = hashlib.sha256(json.dumps(pins, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    require(type(pins) is dict and pins and canonical == preflight['source_pins']['canonical_sha256'],
            'source inventory identity differs')
    config = read_pinned(launch['config'], launch['config_sha256'])
    require(config['stage'] == launch['stage'] and config['output'] == launch['stage_root']
        and preflight['config_pins'].get(launch['config']) == launch['config_sha256'], 'config binding differs')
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
    record = {'schema': 'rsi-memory-v1.v2-stage-owned-absence/v1',
        'recorded_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'status': 'PASS' if all_absent and unchanged and implementation_unchanged else 'NOT_YET_PROVEN',
        'launch_record': args.launch_record, 'launch_record_sha256': args.launch_sha256,
        'config_sha256': launch['config_sha256'], 'terminal_status': terminal['status'],
        'terminal_sha256': sha(terminal_path), 'cells_sha256': sha(cells_path) if cells_path.exists() else None,
        'recorded_cells': len(cells), 'run_ids': run_ids, 'owned_pids': owned, 'queries': queries,
        'all_owned_absent': all_absent, 'source_pin_count': len(pins),
        'source_pins_canonical_sha256': canonical, 'source_pins_unchanged': unchanged,
        'implementation_manifest_unchanged': implementation_unchanged,
        'no_cleanup_mutations': True, 'no_actor_provider_started': True,
        'scope': 'Exact owned worker/keeper/observer PIDs and production-run container/network/volume labels only; no payload or quality verdict inspected.'}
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
        'pass_path': str((record_dir / 'absence-pass.json').relative_to(ROOT)) if record['status'] == 'PASS' else None,
        'pass_sha256': sha(record_dir / 'absence-pass.json') if record['status'] == 'PASS' else None}))

if __name__ == '__main__':
    main()
