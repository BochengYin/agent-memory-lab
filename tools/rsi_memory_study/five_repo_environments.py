"""Provider-free producers for the explicitly registered five-repository extension.

Only public repositories enter the native build producer. Qualification delegates
to the existing opaque harness and stores grader streams without displaying them.
Nothing in this module authorizes a model call or changes the old repository set.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[2]
_PRODUCER_SOURCE_BYTES = Path(__file__).read_bytes()
TOOL = ROOT / "tools/five_repo_solver_images"
PARENT = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
PARENT_LOCK = ROOT / "tools/memory_probe_solver_image/solver-image.lock.json"
NEW_REPOS = ("pytest", "pylint", "scikit-learn", "matplotlib", "astropy")
SCIENTIFIC = {"scikit-learn": "sklearn", "matplotlib": "matplotlib", "astropy": "astropy"}
IMAGE_REFERENCE_PREFIX = "agent-memory-lab-memory-probe-solver@"
OWNER = "agent-memory-lab.rsi-new-five-owner"
_IMAGE = re.compile(r"sha256:[a-f0-9]{64}\Z")
_COMMIT = re.compile(r"[a-f0-9]{40}\Z")
SCHEMA = "rsi-memory-v1.five-repo-environment-build/v1"


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def file_pin(path: Path) -> dict:
    path = path.resolve()
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": sha(path.read_bytes())}


def write_json(path: Path, document) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x") as stream:
        json.dump(document, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")


def junit_numeric_counts(raw: bytes) -> dict:
    """Read controlled JUnit XML without exporting names, messages or test prose."""
    if len(raw) > 64 * 1024 * 1024 or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("bounded entity-free JUnit XML required")
    tree = ET.fromstring(raw)
    cases = list(tree.iter("testcase"))
    failures = sum(case.find("failure") is not None for case in cases)
    errors = sum(case.find("error") is not None for case in cases)
    skipped = sum(case.find("skipped") is not None for case in cases)
    if any(sum(case.find(tag) is not None for tag in ("failure", "error", "skipped")) > 1 for case in cases):
        raise ValueError("JUnit cases must have one terminal status")
    return {"junit_sha256": sha(raw), "testcase_count": len(cases), "failures": failures,
        "errors": errors, "skipped": skipped, "executed": len(cases) - skipped,
        "passed": len(cases) - skipped - failures - errors}


def command(arguments, *, timeout=60, env=None):
    return subprocess.run(tuple(map(str, arguments)), capture_output=True, timeout=timeout,
                          text=True, env=env or os.environ.copy())


def docker(*arguments, timeout=60):
    result = command(("docker", *arguments), timeout=timeout)
    if result.returncode:
        raise RuntimeError("Docker command failed: " + " ".join(arguments[:2]))
    return result.stdout.strip()


def inspect_image(image: str) -> dict:
    if not _IMAGE.fullmatch(image):
        raise ValueError("an immutable local image content ID is required")
    result = json.loads(docker("image", "inspect", image))
    if len(result) != 1 or result[0]["Id"] != image:
        raise ValueError("local image differs from the exact content ID")
    return result[0]


def _remove_owned(name: str, identity: str) -> bool:
    result = command(("docker", "inspect", "--type", "container", "--format",
        '{{.Id}} {{index .Config.Labels "' + OWNER + '"}}', name), timeout=10)
    if result.returncode:
        return "no such" in result.stderr.lower()
    fields = result.stdout.strip().split()
    if len(fields) != 2 or fields[1] != identity or not re.fullmatch(r"[a-f0-9]{64}", fields[0]):
        return False
    result = command(("docker", "rm", "-f", fields[0]), timeout=20)
    absent = command(("docker", "inspect", "--type", "container", fields[0]), timeout=10)
    return result.returncode == 0 and absent.returncode != 0 and "no such" in absent.stderr.lower()


def owned_run(image: str, arguments: list[str], output: Path, *, mounts=(),
              network="none", timeout=120, memory="1536m", cpus="2", readonly=True,
              tmpfs="/tmp:rw,exec,nosuid,nodev,size=2048m", user="0:0", extra_tmpfs=()) -> dict:
    """Run one owned container; raw streams remain local and are never returned."""
    inspect_image(image)
    output.mkdir(parents=True, exist_ok=False)
    identity = uuid.uuid4().hex
    name = "aml-rsi-new-five-" + identity[:16]
    args = ["create", "--name", name, "--label", OWNER + "=" + identity,
        "--pull=never", "--network", network, "--user", user, "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "512", "--memory", memory,
        "--cpus", cpus, "--tmpfs", tmpfs, "--workdir", "/workspace",
        "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
        "--env", "OPENBLAS_NUM_THREADS=1", "--env", "OMP_NUM_THREADS=1",
        "--env", "CFLAGS=-I/opt/probe-python39/include/python3.9",
        "--env", "LDFLAGS=-L/opt/probe-python39/lib",
        "--env", "MPLBACKEND=Agg", "--env", "MPLCONFIGDIR=/tmp/mplconfig",
        "--env", "HOME=/tmp", "--entrypoint", arguments[0]]
    if readonly:
        args.append("--read-only")
    for mount in extra_tmpfs:
        args += ["--tmpfs", mount]
    for source, target, read_only in mounts:
        args += ["--mount", f"type=bind,source={Path(source).resolve()},target={target}" + (",readonly" if read_only else "")]
    args += [image, *arguments[1:]]
    started = time.monotonic()
    record = {"schema": "rsi-memory-v1.five-repo-owned-container/v1", "image_content_id": image,
        "network": network, "read_only": readonly, "memory": memory, "cpus": cpus,
        "provider_called": False, "cleanup_proven": False, "exit_code": None}
    try:
        container = docker(*args)
        record["container_id"] = container
        completed = command(("docker", "start", "-a", container), timeout=timeout)
        record["exit_code"] = completed.returncode
        for key, raw in (("stdout", completed.stdout), ("stderr", completed.stderr)):
            path = output / (key + ".raw")
            path.write_text(raw)
            record[key] = {"sha256": sha(raw.encode()), "bytes": len(raw.encode())}
        if completed.returncode == 0:
            try:
                result = json.loads(completed.stdout)
                if isinstance(result, dict):
                    record["numeric_result"] = result
            except (ValueError, TypeError):
                pass
    except subprocess.TimeoutExpired:
        record["exception_type"] = "TimeoutExpired"
    finally:
        record["cleanup_proven"] = _remove_owned(name, identity)
        record["elapsed_seconds"] = round(time.monotonic() - started, 3)
        write_json(output / "receipt.json", record)
    return record


def lock_wheels(directory: Path) -> dict:
    """Freeze each downloaded public wheel, including resolved transitive inputs."""
    rows = []
    for path in sorted(directory.glob("*.whl")):
        with zipfile.ZipFile(path) as archive:
            names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA") and name.count("/") == 1]
            if len(names) != 1:
                raise ValueError("wheel must have one distribution metadata entry")
            metadata = archive.read(names[0]).decode()
            name = re.search(r"^Name: (.+)$", metadata, re.M).group(1)
            version = re.search(r"^Version: (.+)$", metadata, re.M).group(1)
        rows.append({"name": name, "version": version, "filename": path.name,
                     "sha256": sha(path.read_bytes()), "bytes": path.stat().st_size})
    if not rows or len({r["name"].lower() for r in rows}) != len(rows):
        raise ValueError("nonempty unique public wheel inputs are required")
    lines = [f'{r["name"]}=={r["version"]} --hash=sha256:{r["sha256"]}' for r in rows]
    (directory.parent / "requirements.lock").write_text("\n".join(lines) + "\n")
    result = {"schema": "rsi-memory-v1.five-repo-public-wheels/v1", "wheels": rows,
              "candidate_project_source_included": False}
    write_json(directory.parent / "wheel-manifest.json", result)
    return result


def build_shared_environment(output: Path, wheel_root: Path) -> dict:
    """Build offline task dependencies without changing the production interpreter."""
    inspect_image(PARENT)
    output.mkdir(parents=True, exist_ok=False)
    context = output / "context"
    context.mkdir()
    shutil.copytree(wheel_root / "wheels", context / "wheels")
    shutil.copyfile(wheel_root / "requirements.lock", context / "requirements.lock")
    for name in ("Dockerfile.shared", "python", "pytest", "rsi_five_native.py", "native_build.py"):
        shutil.copyfile(TOOL / name, context / name)
    tag = "agent-memory-lab-new-five:dependencies-" + uuid.uuid4().hex
    parent_alias = "agent-memory-lab-new-five:parent-" + uuid.uuid4().hex
    docker("tag", PARENT, parent_alias)
    try:
        result = command(("docker", "build", "--network=none", "--pull=false", "--platform=linux/arm64",
            "--build-arg", "PARENT_IMAGE=" + parent_alias, "--tag", tag, "--file", str(context / "Dockerfile.shared"),
            str(context)), timeout=600)
    finally:
        docker("image", "rm", parent_alias)
    (output / "build.stdout").write_text(result.stdout)
    (output / "build.stderr").write_text(result.stderr)
    record = {"schema": SCHEMA, "kind": "source-free-shared-task-dependencies",
        "parent_image_content_id": PARENT, "network": "none", "provider_called": False,
        "build_exit_code": result.returncode, "context_file_sha256s": {
            p.relative_to(context).as_posix(): sha(p.read_bytes()) for p in sorted(context.rglob("*")) if p.is_file()}}
    if result.returncode == 0:
        image = docker("image", "inspect", "--format", "{{.Id}}", tag)
        docker("tag", image, "agent-memory-lab-memory-probe-solver:new-five-shared-" + image[7:23])
        record.update(status="BUILT_NATIVE_UNQUALIFIED", image_content_id=image,
                      image_reference=IMAGE_REFERENCE_PREFIX + image)
        record["image_inspection"] = inspect_image(image)
        lock = json.loads(PARENT_LOCK.read_bytes())
        lock.update(image_content_id=image, image_reference=IMAGE_REFERENCE_PREFIX + image,
            derivative_kind="new-five-source-free-python39-dependencies", parent_solver_image_content_id=PARENT,
            parent_solver_lock_sha256=sha(PARENT_LOCK.read_bytes()), task_python_version="3.9.23",
            task_python_executable="/usr/local/bin/python3.9", task_dependency_manifest=file_pin(wheel_root / "wheel-manifest.json"))
        write_json(output / "solver-image.lock.json", lock)
        record["solver_lock"] = file_pin(output / "solver-image.lock.json")
    else:
        record["status"] = "BLOCKED"
    write_json(output / "build-manifest.json", record)
    return record


def materialize_public_base(mirror: Path, revision: str, destination: Path) -> dict:
    if not _COMMIT.fullmatch(revision) or destination.exists():
        raise ValueError("a public forty-character base and new destination are required")
    raw = subprocess.run(("git", "--git-dir", str(mirror.resolve()), "archive", revision),
                         capture_output=True, check=True, timeout=60).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        if any(member.name.startswith("/") or ".." in Path(member.name).parts for member in archive.getmembers()):
            raise ValueError("unsafe public archive entry")
        destination.mkdir(parents=True)
        archive.extractall(destination, filter="data")
    return {"base_commit": revision, "archive_sha256": sha(raw), "path": str(destination.resolve())}


def build_native_base(repo_id: str, image: str, source: Path, output: Path, revision: str,
                      *, generated_version: str, public_version: str | None = None,
                      mpl_dependencies: Path | None = None) -> dict:
    if repo_id not in SCIENTIFIC or not _COMMIT.fullmatch(revision):
        raise ValueError("native builds require a registered scientific repo and exact public base")
    from tools.five_repo_solver_images.rsi_five_native import generated_version as require_source_version
    version = require_source_version(public_version, revision, explicit_version=generated_version)
    output.mkdir(parents=True, exist_ok=False)
    helper = TOOL / "rsi_five_native.py"
    helper_sha = sha(helper.read_bytes())
    # PYTHONPATH is active before site.pth imports. Merely placing a new helper
    # next to native_build.py cannot replace an older module already in sys.modules.
    launcher = ["/usr/bin/env", "PYTHONPATH=/opt/new-five-runtime", "/usr/local/bin/python3.9", "-B"]
    helper_mount = (helper, "/opt/new-five-runtime/rsi_five_native.py", True)
    probe_program = """import hashlib,json,sys,rsi_five_native
from pathlib import Path
print(json.dumps({'helper_file':rsi_five_native.__file__,
 'helper_sha256':hashlib.sha256(Path(rsi_five_native.__file__).read_bytes()).hexdigest(),
 'actual_python_version':sys.version.split()[0]}))
"""
    bootstrap = owned_run(image, [*launcher, "-c", probe_program], output / "owned-bootstrap",
        mounts=[helper_mount], timeout=60, memory="768m", cpus="1")
    observed = bootstrap.get("numeric_result", {})
    valid_bootstrap = (bootstrap.get("exit_code") == 0 and bootstrap.get("cleanup_proven") is True
        and observed.get("helper_file") == helper_mount[1]
        and observed.get("helper_sha256") == helper_sha
        and type(observed.get("actual_python_version")) is str
        and observed["actual_python_version"].startswith("3.9."))
    if not valid_bootstrap:
        summary = {"schema": "rsi-memory-v1.five-repo-native-build-result/v1", "repo_id": repo_id,
            "base_commit": revision, "provider_called": False, "status": "BLOCKED",
            "build_exit_code": None, "cleanup_proven": bootstrap.get("cleanup_proven") is True,
            "bootstrap_valid": False, "bootstrap_receipt": file_pin(output / "owned-bootstrap/receipt.json"),
            "explicit_source_version": version, "compiler_started": False}
        write_json(output / "native-build-result.json", summary)
        return summary
    native = output / "native"
    native.mkdir()
    arguments = [*launcher, "/opt/new-five-runtime/native_build.py",
        "--source", "/public-source", "--output", "/native-output/cache", "--package", SCIENTIFIC[repo_id],
        "--base-commit", revision, "--generated-version", version]
    if public_version:
        arguments += ["--public-version", str(public_version)]
    mounts = [
        (source, "/public-source", True), (native, "/native-output", False),
        (TOOL / "native_build.py", "/opt/new-five-runtime/native_build.py", True), helper_mount]
    if mpl_dependencies:
        mounts.append((mpl_dependencies, "/opt/new-five-mpl-build-dependencies", True))
    record = owned_run(image, arguments, output / "owned-build", mounts=mounts,
        timeout=1260, memory="2048m", cpus="2")
    manifest = native / "cache/native-manifest.json"
    summary = {"schema": "rsi-memory-v1.five-repo-native-build-result/v1", "repo_id": repo_id,
        "base_commit": revision, "provider_called": False, "native_python_source_in_image": False,
        "status": "BUILT" if record["exit_code"] == 0 and record["cleanup_proven"] and manifest.is_file() else "BLOCKED",
        "build_exit_code": record["exit_code"], "cleanup_proven": record["cleanup_proven"],
        "bootstrap_valid": True, "bootstrap_receipt": file_pin(output / "owned-bootstrap/receipt.json"),
        "explicit_source_version": version, "runtime_helper_sha256": helper_sha}
    if manifest.is_file():
        built = json.loads(manifest.read_bytes())
        summary.update(native_manifest=file_pin(manifest), native_file_count=built["native_file_count"],
                       native_input_sha256=built["native_input_sha256"])
    write_json(output / "native-build-result.json", summary)
    return summary


def assemble_native_cache(repo_id: str, results: list[Path], destination: Path, *, equivalent_bases=()) -> dict:
    """Freeze only compiled modules, generated version metadata and their proofs."""
    if repo_id not in SCIENTIFIC or destination.exists():
        raise ValueError("new scientific native-cache destination required")
    destination.mkdir(parents=True)
    builds = []
    for result in results:
        summary = json.loads(result.read_bytes())
        if summary["status"] != "BUILT" or summary["repo_id"] != repo_id:
            raise ValueError("every registered native base needs a successful owned build")
        source = result.parent / "native/cache"
        native = json.loads((source / "native-manifest.json").read_bytes())
        directory = summary["base_commit"]
        shutil.copytree(source, destination / directory)
        builds.append({"package": SCIENTIFIC[repo_id], "base_commit": directory, "directory": directory,
            "native_input_sha256": native["native_input_sha256"], "native_inputs": native["native_inputs"],
            "native_file_count": native["native_file_count"],
            "public_generated_version": native.get("public_generated_version")})
    for equivalent in equivalent_bases:
        matches = [row for row in builds if row["base_commit"] == equivalent["compiled_base_commit"]]
        if len(matches) != 1 or matches[0]["native_inputs"] != equivalent["native_inputs"]:
            raise ValueError("shared public native cache requires complete exact input-map equivalence")
        row = dict(matches[0])
        row.update(base_commit=equivalent["base_commit"], compiled_base_commit=equivalent["compiled_base_commit"],
                   native_input_equivalence_verified=True)
        builds.append(row)
    registry = {"schema": "rsi-memory-v1.five-repo-native-registry/v1", "repo_id": repo_id,
        "builds": builds, "candidate_python_implementation_copied": False,
        "compiled_input_change_policy": "rebuild-current-candidate-or-pytest-quality-failure"}
    write_json(destination / "registry.json", registry)
    return {"native_base_count": len(builds), "unique_native_build_count": len(results),
            "native_file_count": sum(1 for path in destination.rglob("*.so") if path.is_file()),
            "registry": file_pin(destination / "registry.json")}


def public_smoke_script(repo_id: str) -> str:
    modules = {"pytest": ("pytest", "_pytest"), "pylint": ("pylint",), "scikit-learn": ("sklearn",),
               "matplotlib": ("matplotlib", "mpl_toolkits"), "astropy": ("astropy",)}[repo_id]
    bodies = {
        "pytest": "import pytest\ndef test_public_api():\n    assert pytest.approx(2.0) == 2.0\n",
        "pylint": "from pylint.lint import Run\ndef test_public_api():\n    assert callable(Run)\n",
        "scikit-learn": "from sklearn.preprocessing import StandardScaler\ndef test_public_api():\n    result=StandardScaler().fit_transform([[1.0],[3.0]])\n    assert result.tolist()==[[-1.0],[1.0]]\n",
        "matplotlib": "import matplotlib.pyplot as plt\ndef test_public_api():\n    fig,ax=plt.subplots()\n    ax.plot([0,1],[0,1])\n    fig.canvas.draw()\n    assert len(ax.lines)==1\n    plt.close(fig)\n",
        "astropy": "import astropy.units as u\ndef test_public_api():\n    assert (1000*u.m).to_value(u.km)==1.0\n",
    }
    settings = {"modules": modules, "body": bodies[repo_id], "scientific": repo_id in SCIENTIFIC}
    settings["matplotlib"] = repo_id == "matplotlib"
    settings["pylint"] = repo_id == "pylint"
    settings["astropy"] = repo_id == "astropy"
    settings["pytest"] = repo_id == "pytest"
    return '''import importlib,json,os,subprocess,sys,xml.etree.ElementTree as ET
from pathlib import Path
settings=__SETTINGS__
out={'actual_python_version':sys.version.split()[0],'actual_executable':sys.executable,'candidate_module_paths':{}}
try:
 for name in settings['modules']:
  module=importlib.import_module(name)
  location=module.__file__ or next(iter(module.__path__))
  out['candidate_module_paths'][name]=location
  assert location.startswith('/workspace/')
 if settings['pylint']:
  import astroid
  import importlib.metadata as metadata
  out['astroid_version']=astroid.__version__
  out['astroid_module_path']=astroid.__file__
  out['mccabe_version']=metadata.version('mccabe')
  out['pytest_xdist_version']=metadata.version('pytest-xdist')
 if settings['astropy']:
  import importlib.metadata as metadata
  out['dependency_versions']={name:metadata.version(name) for name in ['hypothesis','astropy-iers-data','pytest-astropy','pytest-openfiles']}
 if settings['pytest']:
  import pygments
  out['pygments_version']=pygments.__version__
 if settings['matplotlib']:
  from matplotlib import ft2font
  out['freetype_version']=ft2font.__freetype_version__
  out['freetype_build_type']=ft2font.__freetype_build_type__
  assert out['freetype_version']=='2.6.1' and out['freetype_build_type']=='local'
 if settings['scientific']:
  import rsi_five_native
  inputs=rsi_five_native.native_inputs(Path('/workspace'))
  identity=rsi_five_native.fingerprint(inputs)
  registry=json.loads(Path('/opt/new-five-native/registry.json').read_text())
  out['native_input_sha256']=identity
  out['native_input_match_count']=sum(row['native_input_sha256']==identity and row['native_inputs']==inputs for row in registry['builds'])
  assert out['native_input_match_count']>=1
 test=Path('/tmp/test_new_five_public_api.py');test.write_text(settings['body'])
 junit=Path('/tmp/new-five-public-smoke.xml')
 p=subprocess.run([sys.executable,'-B','-m','pytest','-q','--noconftest','-p','no:cacheprovider','-c','/dev/null','--junitxml='+str(junit),str(test)],capture_output=True,text=True,timeout=60,env={**os.environ,'PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1','HYPOTHESIS_STORAGE_DIRECTORY':'/tmp/hypothesis'})
 out['public_test_exit_code']=p.returncode
 cases=list(ET.fromstring(junit.read_bytes()).iter('testcase')) if junit.is_file() else []
 failures=sum(case.find('failure') is not None for case in cases);errors=sum(case.find('error') is not None for case in cases);skipped=sum(case.find('skipped') is not None for case in cases)
 out['public_test_counts']={'executed':len(cases)-skipped,'passed':len(cases)-skipped-failures-errors,'failures':failures,'errors':errors,'skipped':skipped}
 out['status']='passed' if p.returncode==0 and out['public_test_counts']=={'executed':1,'passed':1,'failures':0,'errors':0,'skipped':0} else 'failed'
 if out['status']!='passed':out['public_error']=(p.stdout+p.stderr)[-5000:]
except Exception as error:
 out.update(status='failed',exception_type=type(error).__name__,public_error=str(error))
print(json.dumps(out,sort_keys=True))
'''.replace("__SETTINGS__", repr(settings))


def smoke_public_tasks(repo_id: str, image: str, bases: list[dict], base_directory: Path,
                       output: Path, *, interpreters: dict) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    observations = {}
    for row in bases:
        record = owned_run(image, ["/usr/local/bin/python", "-B", "-c", public_smoke_script(repo_id)],
            output / row["task_id"], mounts=[(base_directory / row["base_commit"], "/workspace", True)],
            timeout=90, memory="1536m" if repo_id in SCIENTIFIC else "768m", cpus="1", user="10001:10001")
        observed = record.get("numeric_result", {"status": "failed"})
        expected = interpreters[row["task_id"]]
        observed.update(base_commit=row["base_commit"], owned_run_receipt=file_pin(output / row["task_id"] / "receipt.json"))
        if repo_id == "pylint":
            requirement = (base_directory / row["base_commit"] / "requirements_test_min.txt").read_text()
            expected_astroid = re.search(r"^astroid==([A-Za-z0-9.]+)", requirement, re.M).group(1)
            observed["public_test_astroid_pin"] = expected_astroid
            if observed.get("astroid_version") != expected_astroid:
                observed["status"] = "failed"
            from tools.five_repo_solver_images.rsi_five_native import public_pylint_requirement
            mccabe = public_pylint_requirement(base_directory / row["base_commit"], "mccabe")
            expected_mccabe = "0.6.1" if re.search(r"<\s*0\.7", mccabe) else "0.7.0"
            test_requirements = (base_directory / row["base_commit"] / "requirements_test.txt").read_text()
            expected_xdist = "3.3.1" if re.search(r"^pytest-xdist\s*~=\s*3\.3", test_requirements, re.M) else "2.5.0"
            observed.update(public_mccabe_policy=expected_mccabe, public_xdist_policy=expected_xdist)
            if observed.get("mccabe_version") != expected_mccabe or observed.get("pytest_xdist_version") != expected_xdist:
                observed["status"] = "failed"
        if (not record["cleanup_proven"] or record["exit_code"] != 0
                or observed.get("actual_python_version") != expected["python_version"]
                or observed.get("actual_executable") != expected["executable"]):
            observed["status"] = "failed"
        observations[row["task_id"]] = observed
    result = {"schema": "rsi-memory-v1.five-repo-public-task-smokes/v1", "repo_id": repo_id,
        "image_content_id": image, "task_interpreters": interpreters, "observations": observations,
        "all_passed": all(row["status"] == "passed" for row in observations.values()),
        "provider_called": False, "private_assets_used": False}
    write_json(output / "public-smoke-matrix.json", result)
    return result


def build_repo_environment(repo_id: str, output: Path, parent_lock: Path, *, native_cache: Path | None = None,
                           astroid_wheels: Path | None = None, harness_pin: dict | None = None,
                           pytest_wheels: Path | None = None, pytest_metadata: Path | None = None,
                           python38_image: str | None = None, python38_inputs: Path | None = None,
                           mpl_dependencies: Path | None = None, mpl_archive_plugin_wheels: Path | None = None,
                           runtime_inputs: Path | None = None, pylint_extras: Path | None = None) -> dict:
    if repo_id not in NEW_REPOS:
        raise ValueError("only the explicitly registered five repositories are supported")
    parent = json.loads(parent_lock.read_bytes())
    parent_image = parent["image_content_id"]
    inspect_image(parent_image)
    output.mkdir(parents=True, exist_ok=False)
    context = output / "context"
    context.mkdir()
    for name in ("python", "pytest", "rsi_five_native.py", "native_build.py", "select_task_python.py", "astropy_pytest_plugins.py"):
        shutil.copyfile(TOOL / name, context / name)
    lines = ["ARG PARENT_IMAGE", "FROM ${PARENT_IMAGE}", "USER 0:0",
        "COPY --chmod=0555 python /usr/local/bin/python", "COPY --chmod=0555 pytest /usr/local/bin/pytest",
        "COPY --chmod=0555 pytest /usr/local/bin/py.test",
        "COPY rsi_five_native.py /opt/probe-python39/lib/python3.9/site-packages/rsi_five_native.py",
        "COPY select_task_python.py /opt/new-five-runtime/select_task_python.py",
        "COPY astropy_pytest_plugins.py /opt/new-five-runtime/astropy_pytest_plugins.py",
        "COPY native_build.py /opt/new-five-runtime/native_build.py"]
    python38_alias = None
    if python38_image is not None:
        if repo_id != "pytest" or python38_inputs is None:
            raise ValueError("the extra historical interpreter is finite to pytest")
        inspect_image(python38_image)
        python38_alias = "agent-memory-lab-new-five:python38-" + uuid.uuid4().hex
        docker("tag", python38_image, python38_alias)
        shutil.copytree(python38_inputs, context / "python38-inputs")
        prelude = ["ARG PYTHON38_IMAGE", "ARG PARENT_IMAGE", "FROM ${PYTHON38_IMAGE} AS task38",
            "COPY python38-inputs/ /inputs/",
            "RUN python -m pip install --disable-pip-version-check --no-index --no-deps --no-compile --require-hashes --find-links /inputs/wheels --requirement /inputs/requirements.lock"]
        lines = prelude + lines[1:]
        lines += ["USER 0:0", "COPY --from=task38 /usr/local/ /opt/probe-python38/",
            "COPY rsi_five_native.py /opt/probe-python38/lib/python3.8/site-packages/rsi_five_native.py",
            "RUN printf 'import rsi_five_native; rsi_five_native.install()\\n' > /opt/probe-python38/lib/python3.8/site-packages/rsi_five_native.pth && ln -s /opt/probe-python38/bin/python3.8 /usr/local/bin/python3.8 && ln -s /opt/probe-python38/include/python3.8 /usr/local/include/python3.8"]
    if repo_id == "pytest":
        lines += ["RUN /usr/bin/python3 -c 'from pathlib import Path; import shutil; p=Path(\"/opt/probe-python39/lib/python3.9/site-packages\"); entries=[*p.glob(\"pytest\"),*p.glob(\"_pytest\"),*p.glob(\"pytest-*.dist-info\")]; [(shutil.rmtree(e) if e.is_dir() else e.unlink()) for e in entries]'" ]
        if harness_pin is None:
            raise ValueError("pytest requires the exact separate Python 3.11 harness file commitment")
        if pytest_metadata is None or pytest_wheels is None:
            raise ValueError("pytest requires public generated-version metadata and self-test dependencies")
        shutil.copyfile(pytest_metadata, context / "pytest-version-metadata.json")
        shutil.copytree(pytest_wheels, context / "pytest-wheels")
        lines += ["COPY pytest-version-metadata.json /opt/new-five-runtime/pytest-version-metadata.json",
            "COPY pytest-wheels/ /opt/new-five-build-inputs/pytest-wheels/",
            "RUN /usr/local/bin/python3.9 -m pip install --disable-pip-version-check --no-index --no-deps --no-compile --find-links /opt/new-five-build-inputs/pytest-wheels more-itertools==9.1.0 wcwidth==0.2.6 argcomplete==2.1.2 mock==5.0.2 nose==1.3.7 xmlschema==2.2.3 elementpath==4.1.0 pluggy==0.13.1"]
    if astroid_wheels is not None:
        shutil.copytree(astroid_wheels, context / "astroid-wheels")
        lines += ["COPY astroid-wheels/ /opt/new-five-build-inputs/astroid-wheels/",
            "RUN for v in 2.9.3 2.11.2 2.11.4 2.11.5 2.11.6 2.12.2 3.0.0a8; do /usr/local/bin/python3.9 -m pip install --disable-pip-version-check --no-index --no-deps --no-compile --target /opt/new-five-astroid/$v --find-links /opt/new-five-build-inputs/astroid-wheels astroid==$v; done"]
    if native_cache is not None:
        shutil.copytree(native_cache, context / "native-cache")
        lines += ["COPY native-cache/ /opt/new-five-native/"]
    if mpl_dependencies is not None:
        shutil.copytree(mpl_dependencies, context / "mpl-build-dependencies")
        lines += ["COPY mpl-build-dependencies/ /opt/new-five-mpl-build-dependencies/"]
    if mpl_archive_plugin_wheels is not None:
        if repo_id != "matplotlib":
            raise ValueError("the archive build plugin is finite to Matplotlib")
        shutil.copytree(mpl_archive_plugin_wheels, context / "mpl-archive-plugin-wheels")
        lines += ["COPY mpl-archive-plugin-wheels/ /opt/new-five-build-inputs/mpl-archive-plugin-wheels/",
            "RUN /usr/local/bin/python3.9 -m pip install --disable-pip-version-check --no-index --no-deps --no-compile --find-links /opt/new-five-build-inputs/mpl-archive-plugin-wheels setuptools-scm-git-archive==1.4 pybind11==2.10.4"]
    if runtime_inputs is not None:
        shutil.copytree(runtime_inputs, context / "runtime-inputs")
        lines += ["COPY runtime-inputs/ /opt/new-five-build-inputs/runtime-inputs/",
            "RUN /usr/local/bin/python3.9 -m pip install --disable-pip-version-check --no-index --no-deps --no-compile --require-hashes --find-links /opt/new-five-build-inputs/runtime-inputs/wheels --requirement /opt/new-five-build-inputs/runtime-inputs/requirements.lock"]
    if pylint_extras is not None:
        if repo_id != "pylint":
            raise ValueError("finite Pylint extra dependency prefixes required")
        shutil.copytree(pylint_extras, context / "pylint-runtime-inputs")
        lines += ["COPY pylint-runtime-inputs/ /opt/new-five-build-inputs/pylint-runtime-inputs/",
            "RUN /usr/local/bin/python3.9 -m pip install --disable-pip-version-check --no-index --no-deps --no-compile --target /opt/new-five-pylint-extras/mccabe-0.6.1 --find-links /opt/new-five-build-inputs/pylint-runtime-inputs/wheels mccabe==0.6.1 && /usr/local/bin/python3.9 -m pip install --disable-pip-version-check --no-index --no-deps --no-compile --target /opt/new-five-pylint-extras/xdist-3.3.1 --find-links /opt/new-five-build-inputs/pylint-runtime-inputs/wheels pytest-xdist==3.3.1"]
    lines += ["USER 10001:10001", "WORKDIR /workspace"]
    if repo_id == "matplotlib":
        lines.insert(-2, "ENV MPLCONFIGDIR=/tmp/mplconfig")
    (context / "Dockerfile").write_text("\n".join(lines) + "\n")
    parent_alias = "agent-memory-lab-new-five:repo-parent-" + uuid.uuid4().hex
    tag = "agent-memory-lab-memory-probe-solver:new-five-" + repo_id + "-" + uuid.uuid4().hex
    docker("tag", parent_image, parent_alias)
    try:
        arguments = ["docker", "build", "--network=none", "--pull=false", "--platform=linux/arm64",
            "--build-arg", "PARENT_IMAGE=" + parent_alias]
        if python38_alias:
            arguments += ["--build-arg", "PYTHON38_IMAGE=" + python38_alias]
        result = command((*arguments, "--tag", tag, str(context)), timeout=600)
    finally:
        docker("image", "rm", parent_alias)
        if python38_alias:
            docker("image", "rm", python38_alias)
    (output / "build.stdout").write_text(result.stdout)
    (output / "build.stderr").write_text(result.stderr)
    record = {"schema": SCHEMA, "repo_id": repo_id, "kind": "new-five-candidate-task-runtime",
        "parent_solver_lock": file_pin(parent_lock), "parent_image_content_id": parent_image,
        "network": "none", "provider_called": False, "build_exit_code": result.returncode,
        "context_file_sha256s": {p.relative_to(context).as_posix(): sha(p.read_bytes()) for p in sorted(context.rglob("*")) if p.is_file()}}
    if result.returncode == 0:
        image = docker("image", "inspect", "--format", "{{.Id}}", tag)
        parent.update(image_content_id=image, image_reference=IMAGE_REFERENCE_PREFIX + image,
            derivative_kind="new-five-candidate-python39-runtime", new_five_repo_id=repo_id,
            parent_solver_image_content_id=parent_image, parent_solver_lock_sha256=sha(parent_lock.read_bytes()))
        if native_cache is not None:
            native_policy = {"schema": "rsi-memory-v1.five-repo-native-cache-files/v1", "repo_id": repo_id,
                "cache_root": "/opt/new-five-native", "files": {
                    p.relative_to(native_cache).as_posix(): sha(p.read_bytes()) for p in sorted(native_cache.rglob("*")) if p.is_file()}}
            write_json(output / "native-cache-files.json", native_policy)
            parent["new_five_native_cache"] = file_pin(output / "native-cache-files.json")
        if harness_pin is not None:
            parent["new_five_harness_pytest"] = harness_pin
        if python38_image is not None:
            parent["new_five_python38_source_image_content_id"] = python38_image
            parent["new_five_python38_dependency_manifest"] = file_pin(python38_inputs / "wheel-manifest.json")
        if mpl_dependencies is not None:
            parent["new_five_mpl_build_dependency_manifest"] = file_pin(mpl_dependencies / "dependency-manifest.json")
        if runtime_inputs is not None:
            parent["new_five_runtime_dependency_manifest"] = file_pin(runtime_inputs / "wheel-manifest.json")
        if pylint_extras is not None:
            parent["new_five_pylint_extra_dependency_manifest"] = file_pin(pylint_extras / "wheel-manifest.json")
        if repo_id == "astropy":
            from tools.five_repo_solver_images.astropy_pytest_plugins import PLUGINS
            policy_path = output / "astropy-pytest-plugin-policy.json"
            write_json(policy_path, {
                "schema": "rsi-memory-v1.astropy-public-test-plugin-execution/v1",
                "repo_id": "astropy", "global_plugin_autoload_disabled": True,
                "registration": "explicit_pinned_pytest11_entrypoint_names_in_python_wrapper_argv",
                "plugins": [{"entrypoint": name, "module": module} for name, module in PLUGINS],
                "explicit_disable_and_existing_registration_respected": True,
                "inherited_pytest_options_environment": False,
                "runtime_wrapper_sha256": sha((context / "python").read_bytes()),
                "plugin_argument_helper_sha256": sha((context / "astropy_pytest_plugins.py").read_bytes()),
                "public_project_startup_validation": "separate_actual_original_config_and_conftest_smoke_required",
            })
            parent["new_five_astropy_pytest_plugin_policy"] = file_pin(policy_path)
        write_json(output / "solver-image.lock.json", parent)
        record.update(status="BUILT_NATIVE_UNQUALIFIED", image_content_id=image,
            image_reference=IMAGE_REFERENCE_PREFIX + image, solver_lock=file_pin(output / "solver-image.lock.json"))
    else:
        record["status"] = "BLOCKED"
    write_json(output / "build-manifest.json", record)
    return record


def outer_pytest_junit_command(arguments, junit_root: Path, target: str) -> tuple:
    """Instrument only the trusted process argv; nested pytest gets no flag."""
    command_starts = [index for index in range(len(arguments) - 2)
                      if tuple(arguments[index:index + 3]) == ("python", "-m", "pytest")]
    if len(command_starts) != 1:
        raise ValueError("controlled JUnit requires one canonical outer pytest command")
    start = command_starts[0] + 3
    return (*arguments[:2], "--mount", f"type=bind,source={junit_root.resolve()},target=/rsi-qualification-junit",
            *arguments[2:start], "--junitxml=" + target, *arguments[start:])


@contextmanager
def opaque_grader_streams(directory: Path, *, instrument_junit=True):
    """Capture only to a private local directory; emit no guard/test prose."""
    from tools.rsi_memory_study import qualify
    from tools.rsi_memory_study.five_repo_qualification import qualification_admission_policy
    admission_policy = qualification_admission_policy()
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "instrumenter-source.py").write_bytes(_PRODUCER_SOURCE_BYTES)
    original = qualify._subprocess_runner
    original_task = qualify.qualify_task
    original_invocation = qualify.DockerExecutionEnvironment._run_guard_invocation
    original_reference = qualify._apply_reference_overlay
    active = {}
    streams = []
    junit = directory / "junit"
    junit.mkdir(mode=0o777)
    junit.chmod(0o777)
    created = []
    native_controls = []
    staged_metadata_observations = []
    def capture(arguments, timeout):
        if tuple(arguments[:2]) == ("docker", "create"):
            ordinal = len(created) + 1
            name = arguments[arguments.index("--name") + 1]
            target = f"/rsi-qualification-junit/invocation-{ordinal:04d}.xml"
            if instrument_junit:
                arguments = outer_pytest_junit_command(arguments, junit, target)
            created.append({"ordinal": ordinal, "container_name": name,
                            "junit_file": f"invocation-{ordinal:04d}.xml", **active})
        result = original(arguments, timeout)
        if tuple(arguments[:2]) == ("docker", "create") and result.returncode == 0:
            created[-1]["container_id"] = result.stdout.strip()
        if tuple(arguments[:2]) == ("docker", "wait"):
            invocation = next((row for row in created if row.get("container_id") == arguments[-1]), None)
            if invocation is not None:
                value = result.stdout.strip()
                invocation["process_exit_code"] = int(value) if result.returncode == 0 and re.fullmatch(r"\d{1,3}", value) and int(value) <= 255 else None
        if tuple(arguments[:2]) == ("docker", "logs"):
            ordinal = len(streams) + 1
            invocation = next((row for row in created if row.get("container_id") == arguments[-1]), {})
            row = {"ordinal": ordinal, "docker_logs_exit_code": result.returncode,
                   "process_exit_code": invocation.get("process_exit_code"),
                   "invocation_ordinal": invocation.get("ordinal")}
            for key in ("stdout", "stderr"):
                raw = getattr(result, key).encode()
                path = directory / f"invocation-{ordinal:04d}-{key}.raw"
                path.write_bytes(raw)
                row[key] = {"sha256": sha(raw), "bytes": len(raw)}
            streams.append(row)
        return result
    def wrapped_task(scenario_id, task_id, output, **kwargs):
        active.update(task_id=task_id, kind="reference" if kwargs.get("reference_smoke") else "baseline")
        active["pytest_metadata_scope"] = scenario_id == "swe-context-pytest-online10-v1"
        try:
            return original_task(scenario_id, task_id, output, **kwargs)
        finally:
            active.clear()
    def wrapped_reference(scenario, task_id, candidate):
        from tools.five_repo_solver_images.rsi_five_native import native_inputs
        before = native_inputs(candidate)
        result = original_reference(scenario, task_id, candidate)
        after = native_inputs(candidate)
        changed = before != after
        scientific = any((candidate / relative / "__init__.py").is_file() for relative in ("sklearn", "astropy", "lib/matplotlib"))
        active["reference_native_inputs_changed"] = changed
        native_controls.append({"task_id": task_id, "reference_native_inputs_changed": changed,
                                "scientific_native_rebuild_required": changed and scientific})
        return result
    def wrapped_invocation(self, *args, **kwargs):
        active["partition"] = kwargs["partition"].value
        try:
            metadata_path = ROOT / "artifacts/rsi-memory-v1/environments/new-five-pytest-20261116-001/pytest-version-metadata-003.json"
            if active.get("pytest_metadata_scope") is True and metadata_path.is_file():
                from tools.five_repo_solver_images.rsi_five_native import native_inputs, fingerprint
                versions = json.loads(metadata_path.read_bytes())["versions"]
                known = [row for row in versions if row["task_id"] == active.get("task_id")]
                if len(known) != 1:
                    raise ValueError("exact public pytest version metadata row required")
                staged_metadata_observations.append({"task_id": active["task_id"], "kind": active["kind"],
                    "partition": active["partition"], "staged_fingerprint_matches_registered_public_version":
                    fingerprint(native_inputs(kwargs["candidate"])) == known[0]["build_input_sha256"]})
            return original_invocation(self, *args, **kwargs)
        finally:
            active.pop("partition", None)
    qualify._subprocess_runner = capture
    qualify.qualify_task = wrapped_task
    qualify.DockerExecutionEnvironment._run_guard_invocation = wrapped_invocation
    qualify._apply_reference_overlay = wrapped_reference
    try:
        yield created
    finally:
        qualify._subprocess_runner = original
        qualify.qualify_task = original_task
        qualify.DockerExecutionEnvironment._run_guard_invocation = original_invocation
        qualify._apply_reference_overlay = original_reference
        counts = []
        for row in created:
            if not instrument_junit:
                continue
            path = junit / row["junit_file"]
            numeric = {key: row[key] for key in ("ordinal", "task_id", "kind", "partition") if key in row}
            numeric["junit_present"] = path.is_file()
            if path.is_file():
                raw = path.read_bytes()
                numeric.update(junit_numeric_counts(raw))
            counts.append(numeric)
        write_json(directory / "streams.json", {"schema": "rsi-memory-v1.opaque-grader-streams/v1",
            "raw_content_displayed": False, "provider_called": False, "streams": streams, "junit_counts": counts,
            "instrument_junit": bool(instrument_junit), "inherited_junit_environment": False,
            "qualification_admission_policy": admission_policy,
            "instrumentation_scope": "outer_pytest_argv_only; no_inherited_junit_environment" if instrument_junit else "none",
            "instrumenter_source_sha256": sha(_PRODUCER_SOURCE_BYTES),
            "instrumenter_source": file_pin(directory / "instrumenter-source.py"),
            "native_controls": native_controls,
            "staged_version_metadata_observations": staged_metadata_observations,
            "reference_native_input_observation_count": len(native_controls),
            "reference_native_input_change_count": sum(row["reference_native_inputs_changed"] for row in native_controls),
            "reference_native_rebuild_required_count": sum(row["scientific_native_rebuild_required"] for row in native_controls)})


def qualify_natural_references(recipe_path: Path, output: Path, instrumented_references: dict) -> dict:
    """Replay uninstrumented gold controls, without changing main evaluation."""
    from tools.rsi_memory_study import task_environment as task_env
    from tools.rsi_memory_study import qualify as harness
    from agent_memory_lab.experiment_orchestrator.memory_probe_environment import admit_probe_solver_image
    from agent_memory_lab.execution.new_five_native_build import scope_from_core
    from agent_memory_lab.execution.new_five_public_links import scope_from_core as link_scope_from_core
    from agent_memory_lab.execution.new_five_pytest_cache import scope_from_core as cache_scope_from_core
    from tools.rsi_memory_study.five_repo_qualification import natural_reference_verdicts_valid
    recipe_raw = recipe_path.read_bytes()
    core = task_env._document(recipe_raw)
    if core.pop("schema", None) != task_env.RECIPE_SCHEMA or output.exists():
        raise ValueError("exact recipe and new natural-control output required")
    parent = task_env._catalog()
    _, projections, _ = task_env._validate_core(ROOT, core, parent)
    if set(instrumented_references) != set(projections):
        raise ValueError("natural controls need all exact instrumented gold result references")
    output.mkdir(parents=True)
    image = admit_probe_solver_image(output / "solver-admission", lock_path=ROOT / core["solver_lock"]["path"])
    native_scope = scope_from_core(core, formal_image_content_id=image.image_content_id)
    link_scope = link_scope_from_core(core)
    cache_scope = cache_scope_from_core(core, formal_image_content_id=image.image_content_id)
    def builder(catalog, scenario_id, projection):
        if recipe_path.read_bytes() != recipe_raw:
            raise ValueError("natural-control recipe changed")
        return task_env._build_catalog(catalog, scenario_id, projection, core, image)
    references, statuses = {}, {}
    raw_directory = output.parent / (output.name + "-private-grader-raw")
    with opaque_grader_streams(raw_directory, instrument_junit=False) as invocations:
        for task_id in sorted(projections):
            destination = output / (task_id + "-reference")
            try:
                natural = harness.qualify_task(core["scenario_id"], task_id, destination,
                    scenario_root=ROOT / core["scenario_root"], catalog_builder=builder, reference_smoke=True,
                    evaluation_timeout_seconds=180, new_five_native_build_scope=native_scope,
                    task_interpreter_policy=core.get("task_interpreters", {}).get(task_id),
                    public_repository_link_scope=link_scope, pytest_cache_execution_scope=cache_scope)
            except Exception as error:
                path = destination / "result.json"
                natural = json.loads(path.read_bytes()) if path.is_file() else {
                    "status": "infrastructure_failed", "exception_type": type(error).__name__}
            path = destination / "result.json"
            if path.is_file():
                references[task_id] = file_pin(path)
            instrumented_pin = instrumented_references[task_id]
            instrumented = task_env._document(task_env._pin(ROOT, instrumented_pin))
            instrumented_request = ROOT / instrumented_pin["path"].rsplit("/", 1)[0] / "request.json"
            natural_request = destination / "request.json"
            request_equal = natural_request.is_file() and json.loads(natural_request.read_bytes()) == json.loads(instrumented_request.read_bytes())
            flags = ("owned_cleanup_proven", "guard_assets_verified", "evaluator_containers_removed", "evaluator_quiescent",
                     "snapshot_unchanged", "all_evaluators_network_none", "reference_candidate_removed")
            accepted = (natural.get("status") == "completed"
                and natural_reference_verdicts_valid(natural.get("partition_statuses"), instrumented.get("partition_statuses"), core["scenario_id"])
                and natural.get("exception_type") is None and natural.get("infrastructure_failure_reason") is None
                and all(natural.get(key) is True for key in flags) and request_equal
                and natural.get("snapshot_sha256") == instrumented.get("snapshot_sha256"))
            statuses[task_id] = {"pass": bool(accepted), "request_equal": request_equal,
                "snapshot_equal": natural.get("snapshot_sha256") == instrumented.get("snapshot_sha256"),
                "partition_statuses": natural.get("partition_statuses", {}), "exception_type": natural.get("exception_type")}
    streams = json.loads((raw_directory / "streams.json").read_bytes())
    expected = {(task, partition) for task in projections for partition in ("target", "regression")}
    observed = {(row.get("task_id"), row.get("partition")) for row in invocations}
    exits_valid = (observed == expected and len(streams["streams"]) == len(invocations)
        and all(row.get("kind") == "reference" and row.get("process_exit_code") ==
                (1 if statuses[row["task_id"]]["partition_statuses"].get(row["partition"]) == "fail" else 0)
                for row in invocations)
        and all(row["docker_logs_exit_code"] == 0 and row["process_exit_code"] in (0, 1) for row in streams["streams"]))
    summary = {"schema": "rsi-memory-v1.five-repo-natural-reference-controls/v1", "scenario_id": core["scenario_id"],
        "natural_reference_status": "PASS" if len(references) == len(projections) and all(row["pass"] for row in statuses.values()) and exits_valid else "BLOCKED",
        "natural_reference_count": len(references), "natural_reference_qualifications": references,
        "natural_reference_streams": file_pin(raw_directory / "streams.json"), "tasks": statuses,
        "provider_called": False, "private_bodies_displayed": False}
    write_json(output / "natural-reference-summary.json", summary)
    return summary


def qualify_environment(recipe_path: Path, output: Path, *, timeout=180, public_project_startup=None) -> dict:
    from tools.rsi_memory_study import task_environment as task_env
    from tools.rsi_memory_study import qualify as harness
    from agent_memory_lab.experiment_orchestrator.memory_probe_environment import admit_probe_solver_image
    from tools.rsi_memory_study.five_repo_qualification import (
        qualification_admission_policy, qualification_counts_valid, qualification_verdicts_valid,
    )
    recipe_raw = recipe_path.read_bytes()
    recipe = task_env._document(recipe_raw)
    if recipe.pop("schema", None) != task_env.RECIPE_SCHEMA or output.exists():
        raise ValueError("an exact new environment recipe and output are required")
    parent = task_env._catalog()
    _, projections, lock = task_env._validate_core(ROOT, recipe, parent)
    output.mkdir(parents=True)
    (output / "environment-recipe.json").write_bytes(recipe_raw)
    image = admit_probe_solver_image(output / "solver-admission", lock_path=ROOT / recipe["solver_lock"]["path"])
    if recipe["scenario_id"] == "swe-context-astropy-online10-v1" and public_project_startup is None:
        public_project_startup = file_pin(output.parent / "public-project-startup-003/startup-matrix.json")
    if public_project_startup is not None:
        startup = json.loads(task_env._pin(ROOT, public_project_startup))
        if (startup.get("all_passed") is not True or startup.get("image_content_id") != image.image_content_id
                or set(startup.get("observations", {})) != set(projections)
                or any(row.get("passed") is not True for row in startup["observations"].values())):
            raise ValueError("all exact pinned public original-project startups must pass before final controls")
    from agent_memory_lab.execution.new_five_native_build import scope_from_core
    from agent_memory_lab.execution.new_five_public_links import scope_from_core as link_scope_from_core
    from agent_memory_lab.execution.new_five_pytest_cache import scope_from_core as cache_scope_from_core
    native_scope = scope_from_core(recipe, formal_image_content_id=image.image_content_id)
    link_scope = link_scope_from_core(recipe)
    cache_scope = cache_scope_from_core(recipe, formal_image_content_id=image.image_content_id)
    def builder(catalog, scenario_id, projection):
        if recipe_path.read_bytes() != recipe_raw:
            raise ValueError("qualification recipe changed")
        return task_env._build_catalog(catalog, scenario_id, projection, recipe, image)
    qualifications, task_results = {}, {}
    raw_directory = output.parent / (output.name + "-private-grader-raw")
    with opaque_grader_streams(raw_directory):
        for task_id in sorted(projections):
            qualifications[task_id], task_results[task_id] = {}, {}
            for kind in ("baseline", "reference"):
                destination = output / (task_id + "-" + kind)
                try:
                    row = harness.qualify_task(recipe["scenario_id"], task_id, destination,
                        scenario_root=ROOT / recipe["scenario_root"], catalog_builder=builder,
                        reference_smoke=kind == "reference", evaluation_timeout_seconds=timeout,
                        new_five_native_build_scope=native_scope,
                        task_interpreter_policy=recipe.get("task_interpreters", {}).get(task_id),
                        public_repository_link_scope=link_scope, pytest_cache_execution_scope=cache_scope)
                except Exception as error:
                    result_path = destination / "result.json"
                    row = json.loads(result_path.read_bytes()) if result_path.is_file() else {
                        "status": "infrastructure_failed", "exception_type": type(error).__name__, "partition_statuses": {}}
                task_results[task_id][kind] = {key: row.get(key) for key in (
                    "status", "partition_statuses", "exception_type", "infrastructure_failure_reason")}
                if (destination / "result.json").is_file():
                    qualifications[task_id][kind] = file_pin(destination / "result.json")
    streams = json.loads((raw_directory / "streams.json").read_bytes())
    counts = streams["junit_counts"]
    eligible = []
    for task_id, kinds in task_results.items():
        accepted = True
        for kind, row in kinds.items():
            accepted &= row["status"] == "completed" and qualification_verdicts_valid(kind, row["partition_statuses"], recipe["scenario_id"])
            for partition in ("target", "regression"):
                observed = [c for c in counts if c.get("task_id") == task_id and c.get("kind") == kind and c.get("partition") == partition]
                accepted &= bool(observed)
                for c in observed:
                    accepted &= bool(c.get("junit_present")) and qualification_counts_valid(kind, partition, c, recipe["scenario_id"])
                if observed:
                    numeric_status = "fail" if any(c.get("failures", 0) > 0 for c in observed) else "pass"
                    accepted &= row["partition_statuses"].get(partition) == numeric_status
        task_results[task_id]["eligible"] = bool(accepted)
        if accepted:
            eligible.append(task_id)
    result = {"schema": "rsi-memory-v1.five-repo-environment-summary/v1",
        "status": "READY" if len(eligible) == len(projections) else "BLOCKED", "scenario_id": recipe["scenario_id"],
        "task_count": len(projections), "eligible_task_count": len(eligible),
        "provider_called": False, "private_bodies_displayed": False, "tasks": task_results,
        "junit_counts": counts, "opaque_stream_manifest": file_pin(raw_directory / "streams.json"),
        "qualification_admission_policy": qualification_admission_policy(),
        "baseline_regression_policy": qualification_admission_policy()["baseline_regression"]}
    result["initial_regression_metrics"] = {
        task_id: {"status": kinds["baseline"]["partition_statuses"].get("regression"),
            **{key: sum(row[key] for row in counts if row.get("task_id") == task_id and row.get("kind") == "baseline" and row.get("partition") == "regression")
               for key in ("executed", "passed", "failures", "errors", "skipped")}}
        for task_id, kinds in task_results.items()
        if any(row.get("task_id") == task_id and row.get("kind") == "baseline" and row.get("partition") == "regression" and row.get("junit_present") for row in counts)}
    result["reference_regression_metrics"] = {
        task_id: {"status": kinds["reference"]["partition_statuses"].get("regression"),
            **{key: sum(row[key] for row in counts if row.get("task_id") == task_id and row.get("kind") == "reference" and row.get("partition") == "regression" and row.get("junit_present"))
               for key in ("executed", "passed", "failures", "errors", "skipped")}}
        for task_id, kinds in task_results.items()
        if any(row.get("task_id") == task_id and row.get("kind") == "reference" and row.get("partition") == "regression" and row.get("junit_present") for row in counts)}
    disclosure = output.parent / "environment-helper-disclosure-001.json"
    if disclosure.is_file():
        result.update(fully_blind_environment_helper=False, environment_helper_disclosure=file_pin(disclosure))
    build_policy = output.parent / "nonisolated-build-policy-001.json"
    if build_policy.is_file():
        result["controlled_native_build_policy"] = file_pin(build_policy)
    if public_project_startup is not None:
        result["public_original_project_startup"] = public_project_startup
    result.update(reference_native_input_change_count=streams["reference_native_input_change_count"],
                  reference_native_rebuild_required_count=streams["reference_native_rebuild_required_count"],
                  reference_native_input_observation_count=streams["reference_native_input_observation_count"])
    if len(eligible) == len(projections):
        natural = qualify_natural_references(recipe_path, output / "natural-reference-controls",
            {task: kinds["reference"] for task, kinds in qualifications.items()})
        for key in ("natural_reference_status", "natural_reference_count", "natural_reference_qualifications", "natural_reference_streams"):
            result[key] = natural[key]
        result["natural_reference_summary"] = file_pin(output / "natural-reference-controls/natural-reference-summary.json")
        if natural["natural_reference_status"] != "PASS":
            result["status"] = "BLOCKED"
    if result["status"] == "READY":
        manifest = {"schema": task_env.MANIFEST_SCHEMA, **recipe, "qualifications": qualifications,
                    "qualification_observations": file_pin(raw_directory / "streams.json")}
        path = output / "environment-manifest.json"
        write_json(path, manifest)
        task_env.verify_task_environment(ROOT, file_pin(path))
        result["environment_manifest"] = file_pin(path)
    write_json(output / "aggregate-summary.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    wheels = sub.add_parser("lock-wheels")
    wheels.add_argument("directory", type=Path)
    build = sub.add_parser("build-shared")
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--wheel-root", type=Path, required=True)
    qualification = sub.add_parser("qualify")
    qualification.add_argument("--recipe", type=Path, required=True)
    qualification.add_argument("--output", type=Path, required=True)
    qualification.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    if args.command == "lock-wheels":
        result = lock_wheels(args.directory)
        print(json.dumps({"wheel_count": len(result["wheels"])}))
    elif args.command == "build-shared":
        result = build_shared_environment(args.output, args.wheel_root)
        print(json.dumps({k: result[k] for k in ("status", "build_exit_code", "image_content_id") if k in result}))
    else:
        print(json.dumps(qualify_environment(args.recipe, args.output, timeout=args.timeout)))


if __name__ == "__main__":
    main()
