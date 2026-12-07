"""Read only exact owned terminal processes and Docker labels; never clean up."""
from pathlib import Path
import argparse
import datetime
import json
import os
import re
import subprocess
from campaign_stage import COHORT, ROOT, require, inside, read_ref, sha, verify, write_new


def query(argv, absent_exit, *, env=None):
    row = {'argv': argv, 'absent': False}
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=20, env=env)
        require(len(result.stdout.encode()) + len(result.stderr.encode()) <= 65536,
            'resource metadata exceeded limit')
        row.update(exit_code=result.returncode, stdout=result.stdout, stderr=result.stderr,
            absent=result.returncode == absent_exit and not result.stdout.strip() and not result.stderr.strip())
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        row['error_type'] = type(error).__name__
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--launch', required=True)
    parser.add_argument('--sha256', required=True)
    args = parser.parse_args()
    launch_ref = {'path': args.launch, 'sha256': args.sha256}
    launch = read_ref(launch_ref)
    require(launch.get('schema') == 'rsi-memory-v1.public-challenge-stage-launch/v1'
        and launch.get('status') == 'STARTED' and launch.get('cohort_id') == COHORT
        and launch.get('replacement_or_retry') is False, 'not this exact owned phase')
    pre, config, output, record_dir = verify(launch['preflight'], reserved=True, require_new_output=False)
    require(inside(args.launch).parent == record_dir and launch['config'] == pre['config']
        and launch['phase'] == pre['phase'] and launch['stage_root'] == config['output']
        and sha(record_dir / 'reservation.json') == launch['reservation_sha256'], 'owned launch changed')
    require(pre['close_reader'] == {'path': str(Path(__file__).resolve().relative_to(ROOT)),
        'sha256': sha(Path(__file__))}, 'close reader identity changed')
    require(not (record_dir / 'absence-pass.json').exists(), 'absence already sealed')
    terminal_path = inside(config['output'] + '/terminal.json')
    cells_path = inside(config['output'] + '/cells.json', existing=False)
    terminal = json.loads(terminal_path.read_bytes())
    cells = json.loads(inside(config['output'] + '/cells.json').read_bytes()) if cells_path.exists() else []
    require(terminal.get('status') in ('finished', 'stopped') and type(cells) is list
        and all(c.get('status') != 'running' for c in cells)
        and type(terminal.get('recorded_cells')) is int and terminal['recorded_cells'] >= 0
        and terminal.get('recorded_cells') == len(cells), 'whole stage not terminal')
    if 'completed_cells' in terminal:
        require(type(terminal['completed_cells']) is int and terminal['completed_cells'] >= 0,
            'terminal completed count must be an integer')
    planned = {c['cell_id'] for c in config['cells']}
    require(len(cells) <= len(planned) and len({c.get('cell_id') for c in cells}) == len(cells)
        and all(c.get('cell_id') in planned and c.get('stage') == config['stage'] for c in cells),
        'unknown or repeated cell identity')
    if terminal['status'] == 'finished':
        require(terminal.get('completed_cells') == len(cells) == len(planned), 'finished count mismatch')
    run_ids = [c['run_id'] for c in cells if c.get('run_id') is not None]
    require(all(type(run) is str and re.fullmatch('mp2-[0-9a-f]{10}-[0-9a-f]{12}', run)
        for run in run_ids) and len(run_ids) == len(set(run_ids)), 'invalid run identity')
    require(all(c.get('run_id') is not None or c.get('status') in ('not_started', 'source_unavailable')
        for c in cells), 'started cell lacks owned identity')
    pids = [launch[k] for k in ('worker_pid', 'keepawake_pid', 'observer_pid')]
    require(all(type(pid) is int and pid > 0 for pid in pids) and len(set(pids)) == 3, 'invalid owned PID')
    owned = [{'kind': kind, 'pid': pid,
        **query(['ps', '-p', str(pid), '-o', 'pid=', '-o', 'stat=', '-o', 'comm='], 1)}
        for kind, pid in zip(('worker', 'keepawake', 'observer'), pids)]
    env = dict(os.environ)
    env.pop('DOCKER_CONTEXT', None)
    env['DOCKER_HOST'] = f"unix://{Path.home() / '.docker/run/docker.sock'}"
    queries = []
    for run in run_ids:
        label = 'label=agent-memory-lab.production-run=' + run
        for argv in (['docker', 'ps', '-aq', '--filter', label],
                ['docker', 'network', 'ls', '-q', '--filter', label],
                ['docker', 'volume', 'ls', '-q', '--filter', label]):
            queries.append({'run_id': run, **query(argv, 0, env=env)})
    absent = all(q['absent'] for q in owned + queries)
    record = {'schema': 'rsi-memory-v1.public-challenge-owned-absence/v1',
        'status': 'PASS' if absent else 'NOT_YET_PROVEN', 'cohort_id': COHORT, 'phase': pre['phase'],
        'recorded_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'launch': launch_ref, 'terminal_sha256': sha(output / 'terminal.json'),
        'cells_sha256': sha(output / 'cells.json') if (output / 'cells.json').exists() else None,
        'owned_pids': owned, 'queries': queries, 'run_ids': run_ids, 'all_owned_absent': absent,
        'source_pins_unchanged': True, 'source_pins': pre['source_pins'],
        'source_pins_canonical_sha256': pre['source_pins_canonical_sha256'],
        'no_cleanup_mutations': True, 'no_actor_provider_started': True,
        'scope': 'Exact three owned PID identities and exact recorded run labels only; source verified before queries.'}
    fd = os.open(record_dir / 'absence-observations.jsonl',
        os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, (json.dumps(record, sort_keys=True) + '\n').encode()); os.fsync(fd)
    finally:
        os.close(fd)
    if absent:
        verify(launch['preflight'], reserved=True, require_new_output=False)
        write_new(record_dir / 'absence-pass.json', record)
    print(json.dumps({'status': record['status'], 'owned_pids': len(owned), 'run_ids': len(run_ids),
        'queries': len(queries), 'pass_path': str((record_dir / 'absence-pass.json').relative_to(ROOT)) if absent else None,
        'pass_sha256': sha(record_dir / 'absence-pass.json') if absent else None}))


if __name__ == '__main__':
    main()
