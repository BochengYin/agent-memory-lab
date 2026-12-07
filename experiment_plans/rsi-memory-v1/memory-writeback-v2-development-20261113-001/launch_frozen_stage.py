"""Launch one finite frozen v2 stage once; no retry, rescue or source mutation."""
from pathlib import Path
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess

ROOT = Path(__file__).resolve().parents[3]
HELPERS = tuple('tools/rsi_memory_study/' + name for name in (
    'run_stage.py', 'profiles.py', 'diagnostics.py', 'source_evidence.py', 'source_trace.py',
    'mechanisms.py', 'codex01591_image.py', 'lesson_stage.py', 'transferable_lessons.py',
    'legacy_source.py'))
SOURCES = {'swe-context-sympy-10': {'exp-18199', 'exp-19487', 'exp-21055'},
           'memory-probe-synthetic-v2': {'numeric-source-v1', 'render-source-python-v1'}}
TARGETS = {'swe-context-sympy-10': {'rel-17377', 'rel-18212', 'rel-19558', 'rel-19484',
                                 'rel-21203', 'rel-21309', 'rel-9384'},
           'memory-probe-synthetic-v2': {'numeric-columns-v1', 'numeric-counter-v2',
               'numeric-related-v1', 'numeric-related-v2', 'numeric-unrelated',
               'render-counter-sql-v2', 'render-options-python-v1', 'render-related-python-v1',
               'render-related-sql-v2', 'render-unrelated'}}

def require(value, message):
    if not value:
        raise ValueError(message)

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()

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
    require(sha(path) == digest, 'pinned file changed')
    return json.loads(path.read_bytes())

def implementation_manifest():
    # Exact selected inventory used by memory_probe_application, without import.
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

def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def write_new(path, value):
    raw = (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2,
                      allow_nan=False) + '\n').encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb', closefd=False) as stream:
            stream.write(raw); stream.flush(); os.fsync(fd)
    finally:
        os.close(fd)
    fsync_directory(path.parent)

def verify(args):
    preflight = read_pinned(args.preflight, args.preflight_sha256)
    require(preflight.get('schema') == 'rsi-memory-v1.v2-stage-preflight/v1'
        and preflight.get('status') == 'PASS' and preflight.get('development_only') is True
        and preflight.get('held_out_admitted') is False, 'preflight did not admit development')
    source = preflight['source_pins']
    require(source['path'] == args.source_pins and source['sha256'] == args.source_pins_sha256,
            'source pin arguments differ from preflight')
    pins = read_pinned(args.source_pins, args.source_pins_sha256)
    require(type(pins) is dict and pins and canonical(pins) == source['canonical_sha256'],
            'source pin inventory changed')
    require(all(type(path) is str and type(digest) is str and re.fullmatch(r'[0-9a-f]{64}', digest)
                and sha(inside(path)) == digest for path, digest in pins.items()), 'source bytes changed')
    require(preflight['implementation_manifest'] == implementation_manifest(),
            'selected implementation inventory or bytes changed')
    helpers = preflight['helper_pins']
    require(type(helpers) is dict and set(helpers) == set(HELPERS)
            and all(pins.get(path) == digest == sha(inside(path)) for path, digest in helpers.items()),
            'execution helper inventory or bytes changed')
    require(preflight['launcher'] == {'path': str(Path(__file__).resolve().relative_to(ROOT)),
                                      'sha256': sha(Path(__file__))}, 'launcher identity changed')
    for key in ('observer', 'close_reader'):
        item = preflight[key]
        require(type(item) is dict and set(item) == {'path', 'sha256'}
                and sha(inside(item['path'])) == item['sha256'], 'owned helper changed')
    require(preflight['config_pins'].get(args.config) == args.config_sha256,
            'config not predeclared by this preflight')
    config = read_pinned(args.config, args.config_sha256)
    require(config.get('schema') == 'rsi-memory-v1.stage-config/v1'
        and config.get('native_client') == 'codex01591-memory-v2'
        and config.get('profile_id') == 'codex-sol61-medium-memory-v2'
        and re.fullmatch(r'stage[1-5][a-z0-9-]{1,90}', config.get('stage', ''))
        and (config.get('source_seconds'), config.get('reader_seconds'), config.get('idle_seconds'),
             config.get('evaluation_seconds')) == (900, 900, 800, 120)
        and type(config.get('source_attempts')) is int and config['source_attempts'] in (1, 2)
        and not any(key in config for key in ('agent_policy', 'agent_workflow', 'none_prompt_rendering',
                                             'source_package', 'task_environment')),
        'not the finite v2 solver budget/client condition')
    cells = config.get('cells')
    require(type(cells) is list and 1 <= len(cells) <= 12 and all(type(row) is dict for row in cells),
            'one to twelve bounded cells required')
    require(len({row.get('cell_id') for row in cells}) == len(cells)
        and all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}', row.get('cell_id', ''))
                for row in cells), 'cell identities must be unique')
    sources = [row.get('role') == 'source' for row in cells]
    require(not any(sources) or all(sources), 'source/reader stages must be separate')
    for row, is_source in zip(cells, sources):
        require(row.get('task_id') in (SOURCES if is_source else TARGETS).get(row.get('scenario_id'), set())
            and (row.get('arm') == 'source' and row.get('memory') is None if is_source else
                 row.get('role') in ('target', 'retention', 'calibration')
                 and row.get('arm') in ('none', 'matched', 'mismatched')),
                 'cell is outside public qualification/sympy development')
    output = inside(config['output'], existing=False)
    require(Path(config['output']).parts[:2] == ('artifacts', 'rsi-memory-v1')
        and len(Path(config['output']).parts) >= 4 and not output.exists(),
        'stage output must not exist')
    return preflight, config, output

def main():
    parser = argparse.ArgumentParser()
    for key in ('config', 'config-sha256', 'preflight', 'preflight-sha256',
                'source-pins', 'source-pins-sha256'):
        parser.add_argument('--' + key, required=True)
    args = parser.parse_args()
    preflight, config, output = verify(args)
    ledger = output.parent / 'launch-records'
    inside(str(ledger.relative_to(ROOT)), existing=False)
    ledger.mkdir(exist_ok=True)
    record_dir = ledger / output.name
    record_dir.mkdir(exist_ok=False)
    fsync_directory(ledger)
    reservation = {'schema': 'rsi-memory-v1.v2-stage-launch-reservation/v1',
        'status': 'RESERVED_NO_RETRY_NO_REPLACEMENT',
        'recorded_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'config': args.config, 'config_sha256': args.config_sha256,
        'preflight': args.preflight, 'preflight_sha256': args.preflight_sha256,
        'source_pins': args.source_pins, 'source_pins_sha256': args.source_pins_sha256,
        'stage': config['stage'], 'stage_root': config['output'], 'planned_cells': len(config['cells']),
        'launcher_sha256': sha(Path(__file__)), 'close_reader': preflight['close_reader'],
        'observer': preflight['observer'], 'replacement_or_retry': False,
        'observer_scope': 'Existing bounded observer, at most480 iterations with20second sleeps; terminal exact absence is authoritative, not continuous whole-stage coverage.',
        'budget_scope': 'MED/900 per diagnostic attempt; source capture separate LOW/90 phase'}
    write_new(record_dir / 'reservation.json', reservation)  # Durable BEFORE any Popen.
    verify(args)  # Check pinned bytes again after the durable reservation.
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
    started = {**reservation, 'schema': 'rsi-memory-v1.v2-stage-started/v1', 'status': 'STARTED',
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
