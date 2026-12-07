"""Run the selected public Django expressions tests inside Codex's real sandbox."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time
import uuid

from agent_memory_lab.execution.codex_workspace_write_seccomp import staged_codex_workspace_write_seccomp_security_opt
from agent_memory_lab.experiment_orchestrator.memory_probe_environment import admit_probe_solver_image

_SCRIPT = """
import pathlib, shutil, os, subprocess, sys
shutil.copytree('/source', '/workspace', dirs_exist_ok=True, ignore=shutil.ignore_patterns('.git'))
pathlib.Path('/workspace').chmod(0o700)
for p in pathlib.Path('/workspace').rglob('*'):
    if not p.is_symlink(): p.chmod(0o700 if p.is_dir() else 0o600)
os.chdir('/workspace')
for name in ('.git', '.agents', '.codex'): pathlib.Path(name).mkdir(exist_ok=True)
command = ['codex', 'sandbox', '--config', 'sandbox_mode="workspace-write"', '--',
           'env', 'PYTHONPATH=/workspace', sys.executable, 'tests/runtests.py', 'expressions',
           '--settings=test_sqlite', '--parallel=1', '--verbosity=1']
sys.exit(subprocess.call(command))
""".strip()


def validate(workspace: Path, lock: Path, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    image = admit_probe_solver_image(output / "admission-client", lock_path=lock)
    name = f"aml-django-public-probe-{uuid.uuid4().hex}"
    started = time.monotonic()
    with staged_codex_workspace_write_seccomp_security_opt() as seccomp:
        command = ['docker', 'run', '--name', name, '--rm', '--pull=never', '--network=none',
                   '--read-only', '--user', '10001:10001', '--cap-drop=ALL',
                   '--security-opt', 'no-new-privileges', '--security-opt', seccomp,
                   '--pids-limit', '128', '--memory', '768m',
                   '--tmpfs', '/tmp:rw,nosuid,nodev,size=128m',
                   '--tmpfs', '/workspace:rw,nosuid,nodev,uid=10001,gid=10001,size=512m',
                   '--tmpfs', '/home/agent:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700,size=16m',
                   '--env', 'HOME=/home/agent', '--env', 'CODEX_HOME=/home/agent',
                   '--mount', f'type=bind,source={workspace.resolve()},target=/source,readonly',
                   '--workdir', '/workspace', image.image_reference, 'python3.9', '-c', _SCRIPT]
        try:
            completed = subprocess.run(command, capture_output=True, text=True, timeout=180)
        finally:
            subprocess.run(['docker', 'rm', '-f', name], capture_output=True, timeout=30)
    (output / 'public-tests.log').write_text(completed.stdout + completed.stderr)
    observed = subprocess.run(['docker', 'container', 'inspect', name], capture_output=True, timeout=30)
    report = {'image_reference': image.image_reference, 'image_content_id': image.image_content_id,
              'public_repository_revision': 'e1b51edc7e9ac740bc42bc274b11b1521d72399d',
              'public_runner': 'PYTHONPATH=. python3.9 tests/runtests.py expressions --settings=test_sqlite --parallel=1 --verbosity=1',
              'codex_workspace_write_sandbox': True, 'returncode': completed.returncode,
              'elapsed_seconds': time.monotonic() - started, 'cleanup_proven': observed.returncode == 1,
              'command': command}
    (output / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('workspace', 'lock', 'output'): parser.add_argument(f'--{name}', required=True, type=Path)
    a = parser.parse_args()
    r = validate(a.workspace, a.lock, a.output)
    print(json.dumps({k:v for k,v in r.items() if k != 'command'}))
    raise SystemExit(0 if r['returncode'] == 0 and r['cleanup_proven'] else 1)
