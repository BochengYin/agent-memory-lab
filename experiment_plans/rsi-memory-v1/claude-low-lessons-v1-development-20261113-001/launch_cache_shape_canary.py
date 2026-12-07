"""One reserved offline CLI canary; no provider credentials or benchmark calls."""
from pathlib import Path
import datetime
import hashlib
import json
import os
import subprocess


def main():
    root = Path(__file__).resolve().parents[3]
    plan = Path(__file__).resolve().parent
    output = root / 'artifacts/rsi-memory-v1' / plan.name
    source = plan / 'canary-003'
    name = 'aml-claude-lessons-input-canary-20261113-003'
    label = 'agent-memory-lab.cli-input-canary=claude-lessons-20261113-003'
    argv = ['docker', 'run', '--rm', '--name', name, '--label', label, '--network', 'none',
        '--read-only', '--init', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
        '--pids-limit', '128', '--memory', '2g', '--cpus', '2', '--tmpfs',
        '/tmp:rw,exec,nosuid,size=256m,uid=10001,gid=10001', '--tmpfs',
        '/workspace:rw,exec,nosuid,size=16m,uid=10001,gid=10001', '--mount',
        'type=bind,source=' + str(source) + ',target=/opt/lesson-canary,readonly',
        '--entrypoint', 'python3.9',
        'sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41',
        '-B', '/opt/lesson-canary/probe.py']
    reservation = {'schema': 'rsi-memory-v1.claude-input-canary-reservation/v3',
        'recorded_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'container_name': name, 'container_label': label, 'argv': argv,
        'input_sha256': hashlib.sha256((source / 'inputs.json').read_bytes()).hexdigest(),
        'probe_sha256': hashlib.sha256((source / 'probe.py').read_bytes()).hexdigest(),
        'external_network': False, 'real_credentials_used': False, 'real_provider_called': False,
        'formal_evaluations': 0, 'replacement': False, 'scope': 'CLI two-request history compatibility only'}
    path = output / 'canary-reservation-003.json'
    with path.open('x') as stream:
        json.dump(reservation, stream, indent=2); stream.flush(); os.fsync(stream.fileno())
    env = {**os.environ, 'DOCKER_HOST': f"unix://{Path.home() / '.docker/run/docker.sock'}"}
    env.pop('DOCKER_CONTEXT', None)
    result = {'schema': 'rsi-memory-v1.claude-input-canary-execution/v3',
        'container_name': name, 'reservation_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    try:
        completed = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=165)
        result.update(docker_exit_code=completed.returncode,
            docker_stderr_sha256=hashlib.sha256(completed.stderr.encode()).hexdigest())
        with (output / 'canary-output-003.json').open('x') as stream:
            stream.write(completed.stdout)
        try:
            result['observations'] = json.loads(completed.stdout)
        except ValueError:
            result['observations'] = None
    except subprocess.TimeoutExpired:
        result['exception_type'] = 'TimeoutExpired'
        stopped = subprocess.run(['docker', 'stop', '--time', '2', name], env=env,
            capture_output=True, text=True, timeout=10)
        result['exact_owned_timeout_stop_exit_code'] = stopped.returncode
    query = subprocess.run(['docker', 'ps', '-aq', '--filter', 'name=^/' + name + '$',
        '--filter', 'label=' + label], env=env, capture_output=True, text=True, timeout=15)
    result['all_owned_container_absent'] = query.returncode == 0 and not query.stdout.strip() and not query.stderr.strip()
    observed = result.get('observations') or {}
    result['status'] = ('PASS' if result.get('docker_exit_code') == 0
        and observed.get('status') == 'PASS' and result['all_owned_container_absent'] else 'FAIL')
    raw = (json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()
    path = output / 'canary-execution-003.json'
    with path.open('xb') as stream:
        stream.write(raw)
    print(json.dumps({'status': result['status'], 'path': str(path),
        'sha256': hashlib.sha256(raw).hexdigest(), 'observations': observed,
        'all_owned_container_absent': result['all_owned_container_absent']}, sort_keys=True))


if __name__ == '__main__':
    main()
