"""Build the offline Pandas solver from two already-local, content-pinned images."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import uuid

from tools.memory_probe_pandas_solver_image.extract_runtime import DEPENDENCIES

ROOT = Path(__file__).resolve().parent
PARENT = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
EVALUATOR = "sha256:ec502fcb8d6db7cd037b0e23324f35422bd6eb12af777fb1220d21c74b49b24e"
REVISION = "82fa27153e5b646ecdb78cfc6ecf3e1750443892"
INPUTS = ("Dockerfile", "extract_runtime.py", "probe_pandas_native.py", "probe-pandas-native.pth")


def docker(*args: str, timeout: int = 30) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True,
                          text=True, timeout=timeout).stdout.strip()


def build(output: Path, parent_lock: Path, parent_manifest: Path) -> dict:
    lock = json.loads(parent_lock.read_bytes())
    if lock["image_content_id"] != PARENT:
        raise ValueError("Pandas overlay requires the exact final SWE solver")
    for image in (PARENT, EVALUATOR):
        if docker("image", "inspect", "--format", "{{.Id}}", image) != image:
            raise ValueError("local image content differs from frozen identity")
    if hashlib.sha256(parent_manifest.read_bytes()).hexdigest() != lock["build_input_sha256"]["agent-image-admission.json"]:
        raise ValueError("parent manifest differs from parent solver lock")
    output.mkdir(parents=True, exist_ok=False)
    context = output / "context"
    context.mkdir()
    for name in INPUTS:
        shutil.copyfile(ROOT / name, context / name)
    manifest = json.loads(parent_manifest.read_bytes())
    dependencies = {row["name"].lower(): row for row in manifest["dependency_versions"]}
    dependencies.update({name: {"name": name, "version": version} for name, version in DEPENDENCIES.items()})
    manifest["dependency_versions"] = sorted(dependencies.values(), key=lambda r: r["name"].lower())
    (context / "agent-image-admission.json").write_text(json.dumps(manifest, indent=2) + "\n")
    unique = uuid.uuid4().hex
    parent_alias = f"agent-memory-lab-probe-pandas-build-parent:{unique}"
    evaluator_alias = f"agent-memory-lab-probe-pandas-build-native:{unique}"
    tag = f"agent-memory-lab-memory-probe-solver:pandas-build-{unique}"
    docker("tag", PARENT, parent_alias)
    docker("tag", EVALUATOR, evaluator_alias)
    try:
        built = subprocess.run(["docker", "build", "--network=none", "--pull=false", "--platform=linux/arm64",
            "--build-arg", f"PARENT_IMAGE={parent_alias}", "--build-arg", f"PANDAS_EVALUATOR_IMAGE={evaluator_alias}",
            "--tag", tag, str(context)], capture_output=True, text=True, timeout=600)
        (output / "build.log").write_text(built.stdout + built.stderr)
        built.check_returncode()
    finally:
        docker("image", "rm", parent_alias, evaluator_alias)
    image_id = docker("image", "inspect", "--format", "{{.Id}}", tag)
    permanent = f"agent-memory-lab-memory-probe-solver:pandas-sha-{image_id.split(':')[1]}"
    docker("tag", image_id, permanent)
    docker("image", "rm", tag)
    extracted = docker("run", "--rm", "--network=none", "--entrypoint", "cat", image_id,
                       "/opt/probe-pandas-evidence/extracted-files.json")
    (output / "extracted-files.json").write_text(extracted + "\n")
    lock.update(image_content_id=image_id, image_reference=f"agent-memory-lab-memory-probe-solver@{image_id}",
                permanent_tag=permanent, parent_solver_image_content_id=PARENT,
                parent_solver_lock_sha256=hashlib.sha256(parent_lock.read_bytes()).hexdigest(),
                derivative_kind="pandas-offline-native-overlay",
                pandas_native_evaluator_image_content_id=EVALUATOR,
                pandas_native_upstream_revision=REVISION,
                pandas_native_module_count=44,
                pandas_extracted_files_sha256=hashlib.sha256((output / "extracted-files.json").read_bytes()).hexdigest(),
                dependency_versions=manifest["dependency_versions"],
                derivative_build_input_sha256={n: hashlib.sha256((context / n).read_bytes()).hexdigest()
                    for n in (*INPUTS, "agent-image-admission.json")})
    (output / "solver-image.lock.json").write_text(json.dumps(lock, indent=2) + "\n")
    return lock


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("output", "parent-lock", "parent-manifest"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    result = build(args.output, args.parent_lock, args.parent_manifest)
    print(json.dumps({"image_reference": result["image_reference"], "permanent_tag": result["permanent_tag"]}))
