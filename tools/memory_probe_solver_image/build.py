"""Build a separate solver image from a reviewed wheel manifest, offline.

Only explicit public dependency wheels are copied into the build context. The
candidate repository, evaluator image, target tests and credentials are absent.
"""
from __future__ import annotations

import argparse
from email.parser import BytesParser
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import uuid
import zipfile

ROOT = Path(__file__).resolve().parent
PARENT = "sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9"
BUILDER = "python@sha256:20ec607c68642c64c73269ce245aa0f060913f4129d15d9687850aa158e6269c"
TASK_PYTHON = "python@sha256:7bffea15bcc3d7fb87cf10a027986203e4281e078fa2f5b234c30fca291f0834"
TAG = "agent-memory-lab-memory-probe-solver:20260918-v2"
SCHEMA = "memory-probe-v2.solver-image-lock/v1"


def wheel_manifest(wheel_root: Path) -> list[dict[str, str]]:
    rows = []
    names = set()
    for wheel in sorted(wheel_root.iterdir()):
        if wheel.is_symlink() or not wheel.is_file() or wheel.suffix != ".whl":
            raise ValueError("wheel directory must contain only regular wheels")
        with zipfile.ZipFile(wheel) as archive:
            metadata = [n for n in archive.namelist()
                        if n.count("/") == 1 and n.endswith(".dist-info/METADATA")]
            if len(metadata) != 1:
                raise ValueError("wheel must have exactly one package metadata record")
            headers = BytesParser().parsebytes(archive.read(metadata[0]))
        name, version = headers["Name"], headers["Version"]
        if not isinstance(name, str) or re.fullmatch(r"[A-Za-z0-9_.-]+", name) is None:
            raise ValueError("invalid package name")
        if not isinstance(version, str) or re.fullmatch(r"[A-Za-z0-9_.+!-]+", version) is None:
            raise ValueError("invalid package version")
        normalized = re.sub(r"[-_.]+", "-", name).lower()
        if normalized in {"sympy", "sphinx"}:
            raise ValueError("candidate project itself must never be installed")
        if normalized in names:
            raise ValueError("duplicate dependency wheel")
        names.add(normalized)
        rows.append({"name": name, "version": version, "filename": wheel.name,
                     "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()})
    if not {"pytest", "mpmath", "jinja2", "docutils"}.issubset(names):
        raise ValueError("required public testing dependencies absent")
    return sorted(rows, key=lambda item: item["name"].lower())


def prepare_context(wheel_root: Path, destination: Path, task_wheel_root: Path) -> dict:
    rows = wheel_manifest(wheel_root)
    destination.mkdir(parents=True, exist_ok=False)
    (destination / "wheels").mkdir()
    for row in rows:
        shutil.copyfile(wheel_root / row["filename"], destination / "wheels" / row["filename"])
    for name in ("Dockerfile", "pytest"):
        shutil.copyfile(ROOT / name, destination / name)
    requirements = "".join(f'{r["name"]}=={r["version"]} --hash=sha256:{r["sha256"]}\n' for r in rows)
    (destination / "requirements.lock").write_text(requirements)
    task_rows = wheel_manifest(task_wheel_root)
    (destination / "wheels-py39").mkdir()
    for row in task_rows:
        shutil.copyfile(task_wheel_root / row["filename"], destination / "wheels-py39" / row["filename"])
    task_requirements = "".join(f'{r["name"]}=={r["version"]} --hash=sha256:{r["sha256"]}\n' for r in task_rows)
    (destination / "requirements-py39.lock").write_text(task_requirements)
    manifest = json.loads((ROOT.parent / "production_runtime_image" / "agent-image-admission.json").read_bytes())
    manifest["dependency_versions"] = [{"name": r["name"], "version": r["version"]} for r in rows]
    (destination / "agent-image-admission.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return {"schema_version": SCHEMA, "parent_image_content_id": PARENT,
            "builder_image_reference": BUILDER, "platform": "linux/arm64", "wheels": rows,
            "task_python_image_reference": TASK_PYTHON, "task_python_version": "3.9.23",
            "task_python_executable": "/usr/local/bin/python3.9", "task_python_wheels": task_rows,
            "build_input_sha256": {n: hashlib.sha256((destination / n).read_bytes()).hexdigest()
                for n in ("Dockerfile", "pytest", "requirements.lock", "requirements-py39.lock", "agent-image-admission.json")},
            "dependency_versions": manifest["dependency_versions"]}


def build(wheel_root: Path, output: Path, task_wheel_root: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    context = output / "build-context"
    lock = prepare_context(wheel_root, context, task_wheel_root)
    # The frozen local image has a content ID, not a registry manifest digest.
    # Verify it and use a unique temporary alias so BuildKit uses the local cache.
    parent_ref = f"agent-memory-lab-runtime@{PARENT}"
    observed = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", parent_ref],
                              capture_output=True, text=True, check=True, timeout=30).stdout.strip()
    if observed != PARENT:
        raise ValueError("frozen parent image differs from its pin")
    alias = f"agent-memory-lab-probe-build-parent:{uuid.uuid4().hex}"
    subprocess.run(["docker", "tag", parent_ref, alias], check=True, timeout=30)
    try:
        command = ["docker", "build", "--network=none", "--platform=linux/arm64", "--pull=false",
                   "--build-arg", f"PARENT_IMAGE={alias}", "--tag", TAG, str(context)]
        completed = subprocess.run(command, capture_output=True, text=True, timeout=600)
        (output / "build.log").write_text(completed.stdout + completed.stderr)
        completed.check_returncode()
    finally:
        subprocess.run(["docker", "image", "rm", alias], check=True, timeout=30,
                       stdout=subprocess.DEVNULL)
    inspected = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", TAG],
                               capture_output=True, text=True, check=True, timeout=30)
    image_id = inspected.stdout.strip()
    if re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None:
        raise ValueError("invalid image digest")
    # Keep each built image associated with this repository after a later build
    # moves the convenience tag. Docker's local repo@content-id lookup needs it.
    permanent_tag = f"agent-memory-lab-memory-probe-solver:sha-{image_id.split(':')[1]}"
    subprocess.run(["docker", "tag", image_id, permanent_tag], check=True, timeout=30)
    lock.update(image_content_id=image_id,
                image_reference=f"agent-memory-lab-memory-probe-solver@{image_id}",
                permanent_tag=permanent_tag)
    (output / "solver-image.lock.json").write_text(json.dumps(lock, indent=2) + "\n")
    return lock


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--task-wheel-root", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.wheel_root, args.output, args.task_wheel_root), indent=2))
