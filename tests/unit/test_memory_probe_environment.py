from __future__ import annotations

import json
from pathlib import Path
import zipfile

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_environment import (
    DEFAULT_PROBE_SOLVER_LOCK, probe_solver_admission_request,
)
from tools.memory_probe_solver_image.build import wheel_manifest


def _wheel(root: Path, name: str, version: str = "1.0", *, vendor: bool = False):
    path = root / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{name}-{version}.dist-info/METADATA", f"Name: {name}\nVersion: {version}\n")
        if vendor:
            archive.writestr("vendor/example-2.dist-info/METADATA", "Name: example\nVersion: 2\n")
    return path


def _minimal(root: Path):
    for name in ("pytest", "mpmath", "Jinja2", "docutils"):
        _wheel(root, name)


def test_dependency_lock_admission_preserves_agent_tools_and_cli():
    request = probe_solver_admission_request()
    assert request.image_reference.startswith("agent-memory-lab-memory-probe-solver@sha256:")
    assert request.expected_python_version == "3.11.2"
    assert {c.cli_id for c in request.expected_cli_versions} == {"codex", "claude"}
    assert {d.name for d in request.expected_dependency_versions} >= {"pytest", "mpmath", "Jinja2", "docutils"}
    assert len(request.expected_tools) == 1


@pytest.mark.parametrize("field,value", [
    ("parent_image_content_id", "sha256:" + "0" * 64),
    ("image_content_id", "latest"),
    ("image_reference", "some-other-image:latest"),
    ("platform", "linux/amd64"),
])
def test_admission_rejects_lock_identity_mismatch(tmp_path, field, value):
    data = json.loads(DEFAULT_PROBE_SOLVER_LOCK.read_bytes())
    data[field] = value
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        probe_solver_admission_request(lock)


def test_admission_rejects_baked_candidate_project(tmp_path):
    data = json.loads(DEFAULT_PROBE_SOLVER_LOCK.read_bytes())
    data["dependency_versions"].append({"name": "Sphinx", "version": "3.3"})
    lock = tmp_path / "lock.json"
    lock.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="candidate"):
        probe_solver_admission_request(lock)


def test_wheel_manifest_ignores_vendored_metadata_and_hashes_bytes(tmp_path):
    _minimal(tmp_path)
    _wheel(tmp_path, "setuptools", vendor=True)
    rows = wheel_manifest(tmp_path)
    assert len(rows) == 5
    assert all(len(row["sha256"]) == 64 for row in rows)


@pytest.mark.parametrize("name", ["sympy", "Sphinx"])
def test_wheel_manifest_rejects_candidate_package(tmp_path, name):
    _minimal(tmp_path)
    _wheel(tmp_path, name)
    with pytest.raises(ValueError, match="candidate project"):
        wheel_manifest(tmp_path)


def test_wheel_manifest_rejects_symlink(tmp_path):
    _minimal(tmp_path)
    (tmp_path / "alias.whl").symlink_to(tmp_path / "pytest-1.0-py3-none-any.whl")
    with pytest.raises(ValueError, match="regular wheels"):
        wheel_manifest(tmp_path)


def test_wheel_manifest_rejects_missing_required_dependencies(tmp_path):
    _wheel(tmp_path, "pytest")
    with pytest.raises(ValueError, match="required"):
        wheel_manifest(tmp_path)
