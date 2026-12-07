"""Build an isolated, offline xarray dependency prefix from local pinned images.

The agent interpreter and CLI tools stay in the existing solver image.  Only a
sanitized Python 3.10 prefix enters the derivative; xarray itself must come from
the mounted candidate.  No task patch, reference solution or repository is a
Docker build input.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import time
import uuid


PARENT = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
DEPENDENCIES = "sha256:59c03bf6aca273e7553d890d3826943629e97a4a547353aa76e919937b069c94"
SOURCE_BASE = "851dadeb0338403e5021c3fbe80cbc9127ee672d"
TARGET_BASE = "3aa75c8d00a4a2d4acf10d80f76b937cadb666b7"
PREFIX = "/opt/xarray-python310"
GIT_ENV = {"PATH": os.defpath, "HOME": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}

SANITIZER = '''from pathlib import Path
import shutil
site=Path('/usr/local/lib/python3.10/site-packages')
for path in site.iterdir():
    name=path.name.lower()
    remove=('xarray' in name or (path.suffix=='.pth' and '/app/code' in path.read_text()))
    if remove:
        if path.is_dir() and not path.is_symlink():shutil.rmtree(path)
        else:path.unlink()
assert not any('xarray' in p.name.lower() for p in site.iterdir())
assert not any('/app/code' in p.read_text() for p in site.glob('*.pth'))
shutil.rmtree('/app/code')
'''
PYTHON_WRAPPER = '''#!/bin/sh
set -eu
export PYTHONNOUSERSITE=1
exec /opt/xarray-system/lib/ld-linux-aarch64.so.1 \\
    --library-path /opt/xarray-python310/lib:/opt/xarray-system/lib \\
    /opt/xarray-python310/bin/python3.10 "$@"
'''
DEFAULT_PYTHON_WRAPPER = '''#!/bin/sh
set -eu
if [ -f xarray/__init__.py ] || [ -f /workspace/xarray/__init__.py ]; then
    exec /usr/local/bin/python3.10 "$@"
fi
exec /usr/bin/python3 "$@"
'''
PYTEST_WRAPPER = '''#!/bin/sh
set -eu
exec /usr/local/bin/python -m pytest "$@"
'''
ENTRYPOINT = '''#!/bin/sh
set -eu
exec "$@"
'''
DOCKERFILE = '''ARG DEPENDENCY_IMAGE
ARG PARENT_IMAGE
FROM ${DEPENDENCY_IMAGE} AS dependencies
USER 0:0
COPY sanitize.py /sanitize.py
RUN python3 -B /sanitize.py

FROM ${PARENT_IMAGE}
USER 0:0
COPY --from=dependencies /usr/local/ /opt/xarray-python310/
COPY --from=dependencies /usr/lib/aarch64-linux-gnu/ /opt/xarray-system/lib/
RUN rm -f /usr/local/bin/python \\
    && printf "import sys; sys.executable='/usr/local/bin/python3.10'; sys._base_executable=sys.executable\\n" \\
       > /opt/xarray-python310/lib/python3.10/site-packages/rsi_task_runtime.pth
COPY --chmod=0555 python3.10 /usr/local/bin/python3.10
COPY --chmod=0555 python /usr/local/bin/python
COPY --chmod=0555 pytest /usr/local/bin/pytest
COPY --chmod=0555 xarray-entrypoint /usr/local/bin/xarray-entrypoint
LABEL org.agent-memory-lab.purpose="isolated-xarray-public-dependencies" \\
      org.agent-memory-lab.xarray-code="mounted-candidate-only"
USER 10001:10001
WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/xarray-entrypoint"]
'''

PUBLIC_SMOKE = '''import json,platform,sys,subprocess,os,importlib.metadata as m
from pathlib import Path
out={'python':platform.python_version(),'executable':sys.executable}
try:
 import xarray as xr,numpy as np,pandas as pd
 out.update(xarray_path=xr.__file__,xarray_version=xr.__version__,numpy_version=np.__version__,pandas_version=pd.__version__)
 assert xr.__file__=='/workspace/xarray/__init__.py'
 a=xr.DataArray([1.,2.],dims=['x'],coords={'x':[0,1]},attrs={'public_probe':'retained'})
 out['addition_values']=(a+1).values.tolist()
 out['where_values']=a.where(a>1,0).values.tolist()
 assert out['addition_values']==[2.,3.] and out['where_values']==[0.,2.]
 test=Path('/tmp/test_rsi_public_environment.py')
 test.write_text("import xarray as xr\\ndef test_public_array_arithmetic():\\n    assert (xr.DataArray([1,2])+1).values.tolist()==[2,3]\\n")
 p=subprocess.run([sys.executable,'-B','-m','pytest','-q','--no-header','--noconftest','-p','no:cacheprovider','-c','/dev/null',str(test)],env={**os.environ,'PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1'},capture_output=True,text=True,timeout=30)
 out['public_pytest_exit_code']=p.returncode
 out['public_pytest_one_passed']='1 passed' in p.stdout
 out['public_pytest_output_bytes']=len(p.stdout.encode())+len(p.stderr.encode())
 out['status']='passed' if p.returncode==0 and out['public_pytest_one_passed'] else 'public_pytest_failed'
except Exception as error:
 out.update(status='failed',exception_type=type(error).__name__)
 if isinstance(error,ModuleNotFoundError):out['missing_module']=error.name
print(json.dumps(out))
'''

NO_SOURCE_PROBE = '''import importlib.util,importlib.metadata,json,platform
from pathlib import Path
site=Path('/opt/xarray-python310/lib/python3.10/site-packages')
out={'python':platform.python_version(),'xarray_module_absent':importlib.util.find_spec('xarray') is None,
 'xarray_distribution_absent':not any(d.metadata['Name'].lower()=='xarray' for d in importlib.metadata.distributions()),
 'repository_roots_absent':all(not Path(p).exists() for p in ['/app/code','/authoritative','/opt/xarray-source']),
 'xarray_named_runtime_entries':[p.name for p in site.iterdir() if 'xarray' in p.name.lower()],
 'candidate_editable_paths_absent':not any('/app/code' in p.read_text() for p in site.glob('*.pth'))}
print(json.dumps(out))
'''


def _write(path: Path, value) -> None:
    with path.open("x") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")


def _docker(*args: str, timeout=30) -> str:
    result = subprocess.run(("docker", *args), capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError("Docker operation failed: " + " ".join(args[:2]))
    return result.stdout.strip()


def materialize_public_base(mirror: Path, revision: str, destination: Path) -> dict:
    if revision not in (SOURCE_BASE, TARGET_BASE):
        raise ValueError("only the two predeclared public xarray bases may be materialized")
    if destination.exists():
        raise ValueError("public base destination must be new")
    raw = subprocess.run(("git", "--git-dir", str(mirror.resolve()), "archive", revision),
                         env=GIT_ENV, capture_output=True, check=True, timeout=60).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for entry in archive.getmembers():
            if entry.name.startswith("/") or ".." in Path(entry.name).parts:
                raise ValueError("public Git archive contains an unsafe path")
        destination.mkdir(parents=True)
        archive.extractall(destination, filter="data")
    tree = subprocess.run(("git", "--git-dir", str(mirror.resolve()), "rev-parse", revision + "^{tree}"),
                          env=GIT_ENV, capture_output=True, text=True, check=True, timeout=10).stdout.strip()
    return {"revision": revision, "git_tree": tree,
            "archive_sha256": hashlib.sha256(raw).hexdigest(), "path": str(destination.resolve())}


def _remove_owned(name: str, identity: str) -> bool:
    result = subprocess.run(("docker", "inspect", "--type", "container", "--format",
        '{{.Id}} {{index .Config.Labels "agent-memory-lab.rsi-xarray-owner"}}', name),
        capture_output=True, text=True, timeout=5)
    if result.returncode:
        return "no such" in result.stderr.lower()
    fields = result.stdout.strip().split()
    if len(fields) != 2 or fields[1] != identity or not re.fullmatch(r"[a-f0-9]{64}", fields[0]):
        return False
    removed = subprocess.run(("docker", "rm", "-f", fields[0]), capture_output=True, timeout=10)
    absent = subprocess.run(("docker", "inspect", "--type", "container", fields[0]), capture_output=True, timeout=5)
    return removed.returncode == 0 and absent.returncode != 0 and b"no such" in absent.stderr.lower()


def owned_probe(image: str, script: str, *, executable="python3.10", candidate: Path | None = None,
                timeout=60, use_entrypoint=False) -> dict:
    identity = uuid.uuid4().hex
    name = "aml-rsi-xarray-" + identity[:16]
    arguments = ["create", "--name", name, "--label", "agent-memory-lab.rsi-xarray-owner=" + identity,
        "--pull=never", "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt",
        "no-new-privileges", "--pids-limit", "128", "--memory", "768m", "--cpus", "1",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m", "--workdir", "/workspace" if candidate else "/tmp",
        "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1"]
    if candidate:
        arguments += ["--mount", f"type=bind,source={candidate.resolve()},target=/workspace,readonly",
                      "--env", "PYTHONPATH=/workspace"]
    if not use_entrypoint:
        arguments += ["--entrypoint", executable]
    arguments += [image]
    if use_entrypoint:
        arguments += [executable]
    arguments += ["-B", "-c", script]
    record = {"image": image, "network": "none", "read_only": True, "candidate_mounted": candidate is not None}
    started = time.monotonic()
    try:
        container_id = _docker(*arguments)
        if not re.fullmatch(r"[a-f0-9]{64}", container_id):
            raise ValueError("Docker create did not return an exact container ID")
        result = subprocess.run(("docker", "start", "-a", container_id), capture_output=True, text=True, timeout=timeout)
        record.update(exit_code=result.returncode, stdout_bytes=len(result.stdout.encode()), stderr_bytes=len(result.stderr.encode()))
        if result.returncode == 0:
            record["result"] = json.loads(result.stdout)
    except Exception as error:
        record["exception_type"] = type(error).__name__
    finally:
        record["cleanup_proven"] = _remove_owned(name, identity)
        record["elapsed_seconds"] = time.monotonic() - started
    return record


def build_environment(output: Path, parent_lock: Path) -> dict:
    lock = json.loads(parent_lock.read_bytes())
    if lock["image_content_id"] != PARENT:
        raise ValueError("xarray prefix requires the exact dependency-ready solver parent")
    for image in (PARENT, DEPENDENCIES):
        if _docker("image", "inspect", "--format", "{{.Id}}", image) != image:
            raise ValueError("local build input image differs from its pin")
    output.mkdir(parents=True, exist_ok=False)
    context = output / "context"
    context.mkdir()
    inputs = {"Dockerfile": DOCKERFILE, "sanitize.py": SANITIZER, "python3.10": PYTHON_WRAPPER,
              "python": DEFAULT_PYTHON_WRAPPER,
              "pytest": PYTEST_WRAPPER, "xarray-entrypoint": ENTRYPOINT}
    for name, text in inputs.items():
        (context / name).write_text(text)
    identity = uuid.uuid4().hex
    parent_alias = "agent-memory-lab-xarray-build-parent:" + identity
    dependency_alias = "agent-memory-lab-xarray-build-deps:" + identity
    tag = "agent-memory-lab-memory-probe-solver:xarray-build-" + identity
    _docker("tag", PARENT, parent_alias)
    _docker("tag", DEPENDENCIES, dependency_alias)
    try:
        result = subprocess.run(("docker", "build", "--network=none", "--pull=false", "--platform=linux/arm64",
            "--build-arg", "PARENT_IMAGE=" + parent_alias, "--build-arg", "DEPENDENCY_IMAGE=" + dependency_alias,
            "--tag", tag, str(context)), capture_output=True, text=True, timeout=300)
        (output / "build.log").write_text(result.stdout + result.stderr)
        if result.returncode:
            raise RuntimeError("isolated offline xarray image build failed")
    finally:
        _docker("image", "rm", parent_alias, dependency_alias)
    image_id = _docker("image", "inspect", "--format", "{{.Id}}", tag)
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
        raise ValueError("built image identity must be an exact digest")
    permanent = "agent-memory-lab-memory-probe-solver:xarray-sha-" + image_id.split(":")[1]
    _docker("tag", image_id, permanent)
    _docker("image", "rm", tag)
    reference = "agent-memory-lab-memory-probe-solver@" + image_id
    source_check = owned_probe(reference, NO_SOURCE_PROBE)
    _write(output / "source-exclusion.json", source_check)
    result = source_check.get("result", {})
    if (not source_check["cleanup_proven"] or result.get("python") != "3.10.20"
            or not result.get("xarray_module_absent")
            or not result.get("xarray_distribution_absent") or not result.get("repository_roots_absent")
            or not result.get("candidate_editable_paths_absent") or result.get("xarray_named_runtime_entries")):
        raise ValueError("new image source exclusion or runtime validation failed")
    lock.update(image_content_id=image_id, image_reference=reference, permanent_tag=permanent,
        parent_solver_image_content_id=PARENT, parent_solver_lock_sha256=hashlib.sha256(parent_lock.read_bytes()).hexdigest(),
        derivative_kind="xarray-offline-python310-prefix", xarray_dependency_image_content_id=DEPENDENCIES,
        xarray_python_executable="/usr/local/bin/python3.10", xarray_python_version="3.10.20",
        xarray_source_exclusion_sha256=hashlib.sha256((output / "source-exclusion.json").read_bytes()).hexdigest(),
        derivative_build_input_sha256={name: hashlib.sha256((context / name).read_bytes()).hexdigest() for name in inputs})
    _write(output / "solver-image.lock.json", lock)
    return lock


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--parent-lock", required=True, type=Path)
    args = parser.parse_args()
    result = build_environment(args.output, args.parent_lock)
    print(json.dumps({"image_reference": result["image_reference"], "lock": str(args.output / "solver-image.lock.json")}))
