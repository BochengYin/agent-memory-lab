"""Rebuild or verify the digest-locked long-v1 evaluator image chain."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any


TOOL_ROOT = Path(__file__).resolve().parent
LOCK_PATH = TOOL_ROOT / "image-build.lock.json"
ASSET_ROOT = TOOL_ROOT / "assets"
ENTRY_FIELDS = {
    "binding_id",
    "upstream_image",
    "validated_base_recipe",
    "validated_base_tag",
    "validated_base_content_id",
    "validated_base_purpose",
    "python_path",
    "python_version",
    "admission_manifest",
    "admission_manifest_sha256",
    "dependency_versions",
    "output_tag",
    "output_reference",
    "output_content_id",
    "output_purpose",
}


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate lock field: {key}")
        result[key] = value
    return result


def load_lock_payload() -> dict[str, Any]:
    payload = json.loads(LOCK_PATH.read_bytes(), object_pairs_hook=_unique_object)
    if set(payload) != {"schema_version", "platform", "pandas_source_revision", "images"}:
        raise ValueError("image build lock fields must be exact")
    if payload["schema_version"] != "agent-memory-lab.long-v1-evaluator-image-build-lock/v1":
        raise ValueError("unsupported image build lock schema")
    if payload["platform"] != "linux/arm64":
        raise ValueError("long-v1 evaluator images must target linux/arm64")
    if re.fullmatch(r"[0-9a-f]{40}", payload["pandas_source_revision"] or "") is None:
        raise ValueError("pandas_source_revision must be an exact Git object id")
    images = payload["images"]
    if not isinstance(images, list) or len(images) != 12:
        raise ValueError("image build lock must contain exactly 12 images")
    for entry in images:
        if not isinstance(entry, dict) or set(entry) != ENTRY_FIELDS:
            raise ValueError("image build lock entry fields must be exact")
        string_fields = ENTRY_FIELDS - {"dependency_versions"}
        if not all(isinstance(entry[field], str) and entry[field] for field in string_fields):
            raise ValueError("image build lock string values must be non-empty")
        dependencies = entry["dependency_versions"]
        if not isinstance(dependencies, list) or any(
            not isinstance(value, dict)
            or set(value) != {"name", "version"}
            or not all(isinstance(item, str) and item for item in value.values())
            for value in dependencies
        ):
            raise ValueError("dependency_versions must contain exact name/version objects")
        dependency_names = tuple(value["name"].casefold() for value in dependencies)
        if dependency_names != tuple(sorted(set(dependency_names))):
            raise ValueError("dependency_versions must use canonical unique name order")
        if not entry["output_reference"].endswith(entry["output_content_id"]):
            raise ValueError("output reference must bind its exact content ID")
        manifest_path = ASSET_ROOT / entry["admission_manifest"]
        encoded_manifest = manifest_path.read_bytes()
        if hashlib.sha256(encoded_manifest).hexdigest() != entry["admission_manifest_sha256"]:
            raise ValueError("admission manifest bytes differ from the image build lock")
        manifest = json.loads(encoded_manifest, object_pairs_hook=_unique_object)
        if set(manifest) != {
            "schema_version",
            "python_version",
            "node",
            "cli_versions",
            "dependency_versions",
            "tools",
        }:
            raise ValueError("admission manifest fields must be exact")
        if (
            manifest["schema_version"] != 1
            or manifest["python_version"] != entry["python_version"]
            or manifest["node"] is not None
            or manifest["cli_versions"] != []
            or manifest["dependency_versions"] != dependencies
            or manifest["tools"] != []
        ):
            raise ValueError("admission manifest differs from its exact lock declaration")
    if len({entry["binding_id"] for entry in images}) != len(images):
        raise ValueError("image build lock binding ids must be unique")
    return payload


def load_lock() -> tuple[dict[str, Any], ...]:
    return tuple(load_lock_payload()["images"])


def _run(arguments: list[str], *, cwd: Path | None = None) -> str:
    completed = subprocess.run(
        arguments,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"command failed without trusted output: {arguments[0:2]}")
    return completed.stdout.strip()


def _image_id(reference: str) -> str:
    payload = json.loads(_run(["docker", "image", "inspect", reference]))
    if not isinstance(payload, list) or len(payload) != 1:
        raise RuntimeError("Docker returned ambiguous image inspection evidence")
    content_id = payload[0].get("Id")
    if not isinstance(content_id, str) or not content_id.startswith("sha256:"):
        raise RuntimeError("Docker returned an invalid image content ID")
    return content_id


def _require_image(reference: str, expected_content_id: str) -> None:
    if _image_id(reference) != expected_content_id:
        raise RuntimeError(f"local image content differs from lock: {reference}")


def _upstream_content_id(entry: dict[str, str]) -> str:
    return "sha256:" + entry["upstream_image"].rsplit("@sha256:", 1)[1]


def _build_validated_swe(entry: dict[str, str]) -> None:
    _require_image(entry["upstream_image"], _upstream_content_id(entry))
    temporary_base = f"agent-memory-lab-long-v1-build-base:{entry['binding_id']}"
    _run(["docker", "tag", entry["upstream_image"], temporary_base])
    dockerfile = (
        TOOL_ROOT / "Dockerfile.validated-sympy"
        if entry["validated_base_recipe"] == "sympy"
        else TOOL_ROOT / "Dockerfile.validated-swe"
    )
    _run(
        [
            "docker",
            "build",
            "--platform",
            "linux/arm64",
            "--provenance=false",
            "--pull=false",
            "--build-arg",
            f"BASE_IMAGE={temporary_base}",
            "--build-arg",
            f"PURPOSE={entry['validated_base_purpose']}",
            "--build-arg",
            f"UPSTREAM_IMAGE={entry['upstream_image']}",
            "--file",
            str(dockerfile),
            "--tag",
            entry["validated_base_tag"],
            str(TOOL_ROOT),
        ]
    )
    _require_image(entry["validated_base_tag"], entry["validated_base_content_id"])


def _safe_extract(archive: Path, destination: Path) -> None:
    with tarfile.open(archive) as source:
        for member in source.getmembers():
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise RuntimeError("pinned Pandas archive contains an escaping path")
        source.extractall(destination, filter="data")


def _build_validated_pandas(entry: dict[str, str], source: Path, revision: str) -> None:
    if _run(["git", "rev-parse", "HEAD"], cwd=source) != revision:
        raise RuntimeError("Pandas source HEAD differs from the exact lock")
    if _run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=source):
        raise RuntimeError("Pandas source tree is not clean")
    _require_image(entry["upstream_image"], _upstream_content_id(entry))
    temporary_base = "agent-memory-lab-long-v1-build-base:pandas311"
    _run(["docker", "tag", entry["upstream_image"], temporary_base])
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-pandas-build-") as directory:
        root = Path(directory)
        archive = root / "pandas.tar"
        context = root / "context"
        context.mkdir()
        _run(
            ["git", "archive", "--format=tar", "--output", str(archive), revision],
            cwd=source,
        )
        _safe_extract(archive, context)
        shutil.copyfile(
            ASSET_ROOT / "long-v1-evaluator-entrypoint",
            context / "long-v1-evaluator-entrypoint",
        )
        shutil.copyfile(
            ASSET_ROOT / "pandas-_version_meson.py",
            context / "_version_meson.py",
        )
        shutil.copyfile(ASSET_ROOT / "pandas.dockerignore", context / ".dockerignore")
        _run(
            [
                "docker",
                "build",
                "--platform",
                "linux/arm64",
                "--provenance=false",
                "--pull=false",
                "--build-arg",
                f"BASE_IMAGE={temporary_base}",
                "--file",
                str(TOOL_ROOT / "Dockerfile.validated-pandas"),
                "--tag",
                entry["validated_base_tag"],
                str(context),
            ]
        )
    _require_image(entry["validated_base_tag"], entry["validated_base_content_id"])


def _validated_base_reference(entry: dict[str, str]) -> str:
    repository = entry["validated_base_tag"].rsplit(":", 1)[0]
    return f"{repository}@{entry['validated_base_content_id']}"


def _build_admission(
    entry: dict[str, Any],
    *,
    require_locked_output: bool,
) -> str:
    _require_image(entry["validated_base_tag"], entry["validated_base_content_id"])
    _run(
        [
            "docker",
            "build",
            "--platform",
            "linux/arm64",
            "--provenance=false",
            "--pull=false",
            "--network=none",
            "--build-arg",
            f"BASE_IMAGE={entry['validated_base_tag']}",
            "--build-arg",
            f"ADMISSION_MANIFEST={entry['admission_manifest']}",
            "--build-arg",
            f"PYTHON_PATH={entry['python_path']}",
            "--build-arg",
            f"PYTHON_VERSION={entry['python_version']}",
            "--build-arg",
            f"PURPOSE={entry['output_purpose']}",
            "--build-arg",
            f"VALIDATED_BASE_IMAGE={_validated_base_reference(entry)}",
            "--file",
            str(TOOL_ROOT / "Dockerfile.admission"),
            "--tag",
            entry["output_tag"],
            str(ASSET_ROOT),
        ]
    )
    observed_content_id = _image_id(entry["output_tag"])
    if require_locked_output and observed_content_id != entry["output_content_id"]:
        raise RuntimeError("admission image output differs from the exact lock")
    return observed_content_id


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=(
            "verify",
            "build-validated",
            "build-admission",
            "build-admission-candidate",
        ),
    )
    parser.add_argument("--binding", action="append", default=[])
    parser.add_argument("--pandas-source", type=Path)
    parser.add_argument("--allow-networked-build", action="store_true")
    arguments = parser.parse_args()
    lock = load_lock_payload()
    images = tuple(lock["images"])
    selected_ids = set(arguments.binding)
    selected = tuple(
        entry for entry in images if not selected_ids or entry["binding_id"] in selected_ids
    )
    if len(selected) != (len(images) if not selected_ids else len(selected_ids)):
        raise SystemExit("--binding contains an unknown or duplicate binding id")
    if arguments.action == "verify":
        for entry in selected:
            _require_image(entry["validated_base_tag"], entry["validated_base_content_id"])
            _require_image(entry["output_reference"], entry["output_content_id"])
            print(f"PASS {entry['binding_id']} {entry['output_content_id']}")
        return 0
    if arguments.action == "build-validated":
        for entry in selected:
            recipe = entry["validated_base_recipe"]
            if recipe in {"sympy", "pandas"} and not arguments.allow_networked_build:
                raise SystemExit("SymPy/Pandas base builds require --allow-networked-build")
            if recipe == "pandas":
                if arguments.pandas_source is None:
                    raise SystemExit("Pandas base build requires --pandas-source")
                _build_validated_pandas(
                    entry,
                    arguments.pandas_source,
                    lock["pandas_source_revision"],
                )
            else:
                _build_validated_swe(entry)
        return 0
    for entry in selected:
        observed_content_id = _build_admission(
            entry,
            require_locked_output=arguments.action == "build-admission",
        )
        print(f"BUILT {entry['binding_id']} {observed_content_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
