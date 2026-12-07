"""Run named public base tests inside disposable non-root solver workspaces."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

from agent_memory_lab.experiment_orchestrator.memory_probe_environment import (
    DEFAULT_PROBE_SOLVER_LOCK, admit_probe_solver_image,
)
from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    staged_codex_workspace_write_seccomp_security_opt,
)

_SCRIPT = """
import pathlib, shutil, os, subprocess, sys
shutil.copytree('/source', '/workspace', dirs_exist_ok=True)
pathlib.Path('/workspace').chmod(0o700)
for p in pathlib.Path('/workspace').rglob('*'):
    if not p.is_symlink():
        p.chmod(0o700 if p.is_dir() else 0o600)
os.chdir('/workspace')
for name in ('.git', '.agents', '.codex'):
    pathlib.Path(name).mkdir(exist_ok=True)
command = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', sys.argv[1]]
if sys.argv[2] == 'sandbox':
    command = ['codex', 'sandbox', '--config', 'sandbox_mode="workspace-write"', '--', *command]
sys.exit(subprocess.call(command))
""".strip()


def validate(cases: list[tuple[str, Path, str]], output: Path,
             lock_path: Path = DEFAULT_PROBE_SOLVER_LOCK, *, codex_sandbox: bool = False) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    image = admit_probe_solver_image(output / "admission-client", lock_path=lock_path)

    def run(case):
        name, workspace, selector = case
        if re.fullmatch(r"[a-zA-Z0-9_-]+", name) is None:
            raise ValueError("invalid validation name")
        workspace = workspace.resolve(strict=True)
        test = (workspace / selector).resolve(strict=True)
        test.relative_to(workspace)
        if not test.is_file():
            raise ValueError("public test must name one existing base file")
        command = ["docker", "run", "--rm", "--network", "none", "--read-only", "--user", "10001:10001",
                   "--cap-drop=ALL", "--security-opt", "no-new-privileges",
                   "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m",
                   "--tmpfs", "/home/agent:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700,size=16m",
                   "--env", "HOME=/home/agent", "--env", "CODEX_HOME=/home/agent",
                   "--tmpfs", "/workspace:rw,nosuid,nodev,uid=10001,gid=10001,size=512m",
                   "--mount", f"type=bind,source={workspace},target=/source,readonly",
                   "--workdir", "/workspace", image.image_reference, "python3.9", "-c", _SCRIPT,
                   selector, "sandbox" if codex_sandbox else "direct"]
        started = time.monotonic()
        seccomp = staged_codex_workspace_write_seccomp_security_opt() if codex_sandbox else nullcontext(None)
        with seccomp as security_opt:
            if security_opt:
                command[2:2] = ["--security-opt", security_opt]
            completed = subprocess.run(command, capture_output=True, text=True, timeout=180)
        (output / f"{name}.log").write_text(completed.stdout + completed.stderr)
        return {"name": name, "source_workspace": str(workspace), "test_file": selector,
                "test_file_sha256": hashlib.sha256(test.read_bytes()).hexdigest(),
                "returncode": completed.returncode, "elapsed_seconds": time.monotonic() - started,
                "log": f"{name}.log", "command": command}

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, cases))
    report = {"schema_version": "memory-probe-v2.public-solver-tests/v1",
              "image_reference": image.image_reference, "image_content_id": image.image_content_id,
              "candidate_origin": "unchanged public base workspace, disposable writable copy",
              "codex_workspace_write_sandbox": codex_sandbox,
              "all_passed": all(r["returncode"] == 0 for r in results), "tests": results}
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", nargs=3, metavar=("NAME", "WORKSPACE", "TEST_FILE"), required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--lock", type=Path, default=DEFAULT_PROBE_SOLVER_LOCK)
    parser.add_argument("--codex-sandbox", action="store_true")
    args = parser.parse_args()
    report = validate([(n, Path(p), s) for n, p, s in args.case], args.output, args.lock,
                      codex_sandbox=args.codex_sandbox)
    print(json.dumps({"image": report["image_content_id"], "all_passed": report["all_passed"],
                      "results": [{"name": r["name"], "returncode": r["returncode"]} for r in report["tests"]]}))
    raise SystemExit(0 if report["all_passed"] else 1)
