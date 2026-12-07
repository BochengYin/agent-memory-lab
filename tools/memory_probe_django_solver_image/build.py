"""Build two pinned public dependencies over the unchanged final SWE solver."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import uuid
import zipfile
from email.parser import BytesParser

ROOT = Path(__file__).resolve().parent
PARENT = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
ADDED = {"asgiref": "3.8.1", "sqlparse": "0.5.3"}


def build(wheel_root: Path, output: Path, parent_lock: Path, parent_manifest: Path) -> dict:
    lock = json.loads(parent_lock.read_bytes())
    if lock["image_content_id"] != PARENT:
        raise ValueError("Django overlay requires the exact final SWE solver")
    observed = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", lock["image_reference"]],
                              check=True, capture_output=True, text=True, timeout=30).stdout.strip()
    if observed != PARENT:
        raise ValueError("local parent content differs from lock")
    output.mkdir(parents=True, exist_ok=False)
    context = output / "context"
    (context / "wheels").mkdir(parents=True)
    wheels = []
    for p in sorted(wheel_root.iterdir()):
        if p.is_symlink() or not p.is_file() or not p.name.endswith("-py3-none-any.whl"):
            raise ValueError("Django overlay accepts only regular Python 3 universal wheels")
        with zipfile.ZipFile(p) as z:
            records = [n for n in z.namelist() if n.count("/") == 1 and n.endswith(".dist-info/METADATA")]
            if len(records) != 1:
                raise ValueError("invalid wheel metadata")
            m = BytesParser().parsebytes(z.read(records[0]))
        if ADDED.get(m["Name"]) != m["Version"]:
            raise ValueError("unexpected Django overlay wheel")
        wheels.append({"name": m["Name"], "version": m["Version"], "filename": p.name,
                       "sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
        shutil.copyfile(p, context / "wheels" / p.name)
    if {r["name"] for r in wheels} != set(ADDED) or len(wheels) != 2:
        raise ValueError("Django overlay must contain exactly asgiref and sqlparse")
    (context / "requirements.lock").write_text("".join(
        f'{r["name"]}=={r["version"]} --hash=sha256:{r["sha256"]}\n' for r in wheels))
    manifest = json.loads(parent_manifest.read_bytes())
    manifest["dependency_versions"] = sorted(manifest["dependency_versions"] + [
        {"name": r["name"], "version": r["version"]} for r in wheels], key=lambda r:r["name"].lower())
    (context / "agent-image-admission.json").write_text(json.dumps(manifest, indent=2) + "\n")
    shutil.copyfile(ROOT / "Dockerfile", context / "Dockerfile")
    alias = f"agent-memory-lab-probe-django-build-parent:{uuid.uuid4().hex}"
    tag = f"agent-memory-lab-memory-probe-solver:django-build-{uuid.uuid4().hex}"
    subprocess.run(["docker", "tag", lock["image_reference"], alias], check=True, timeout=30)
    try:
        built = subprocess.run(["docker", "build", "--network=none", "--pull=false", "--platform=linux/arm64",
            "--build-arg", f"PARENT_IMAGE={alias}", "--tag", tag, str(context)],
            capture_output=True, text=True, timeout=600)
        (output / "build.log").write_text(built.stdout + built.stderr)
        built.check_returncode()
    finally:
        subprocess.run(["docker", "image", "rm", alias], check=True, timeout=30, stdout=subprocess.DEVNULL)
    image_id = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", tag],
                             check=True, capture_output=True, text=True, timeout=30).stdout.strip()
    permanent = f"agent-memory-lab-memory-probe-solver:django-sha-{image_id.split(':')[1]}"
    subprocess.run(["docker", "tag", image_id, permanent], check=True, timeout=30)
    subprocess.run(["docker", "image", "rm", tag], check=True, timeout=30, stdout=subprocess.DEVNULL)
    lock.update(image_content_id=image_id, image_reference=f"agent-memory-lab-memory-probe-solver@{image_id}",
                permanent_tag=permanent, parent_solver_image_content_id=PARENT,
                parent_solver_lock_sha256=hashlib.sha256(parent_lock.read_bytes()).hexdigest(),
                derivative_kind="django-public-dependency-overlay", added_wheels=wheels,
                dependency_versions=manifest["dependency_versions"],
                task_python_wheels=lock["task_python_wheels"] + wheels,
                derivative_build_input_sha256={n:hashlib.sha256((context/n).read_bytes()).hexdigest()
                    for n in ("Dockerfile", "requirements.lock", "agent-image-admission.json")})
    (output / "solver-image.lock.json").write_text(json.dumps(lock, indent=2) + "\n")
    return lock


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("wheel-root", "output", "parent-lock", "parent-manifest"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    a = parser.parse_args()
    result = build(a.wheel_root, a.output, a.parent_lock, a.parent_manifest)
    print(json.dumps({"image_reference": result["image_reference"], "permanent_tag": result["permanent_tag"]}))
