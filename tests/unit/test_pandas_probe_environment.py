from __future__ import annotations

import importlib.machinery
import json
from pathlib import Path
import sys
from types import ModuleType

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_environment import (
    DEFAULT_PROBE_SOLVER_LOCK, probe_solver_admission_request,
)
from tools.memory_probe_pandas_solver_image import probe_pandas_native
from tools.memory_probe_pandas_solver_image.build import EVALUATOR, PARENT, REVISION
from tools.memory_probe_pandas_solver_image.extract_runtime import DEPENDENCIES, extract


def _lock(tmp_path):
    value = json.loads(DEFAULT_PROBE_SOLVER_LOCK.read_bytes())
    deps = {d["name"].lower(): d for d in value["dependency_versions"]}
    deps.update({name: {"name": name, "version": version} for name, version in DEPENDENCIES.items()})
    value.update(derivative_kind="pandas-offline-native-overlay",
                 parent_solver_image_content_id=PARENT,
                 pandas_native_evaluator_image_content_id=EVALUATOR,
                 pandas_native_upstream_revision=REVISION,
                 pandas_native_module_count=44,
                 pandas_extracted_files_sha256="1" * 64,
                 dependency_versions=list(deps.values()))
    return value, tmp_path / "lock.json"


def test_pandas_admission_preserves_pinned_agent_and_excludes_installed_project(tmp_path):
    value, path = _lock(tmp_path)
    path.write_text(json.dumps(value))
    request = probe_solver_admission_request(path)
    assert request.expected_python_version == "3.11.2"
    assert {c.cli_id for c in request.expected_cli_versions} == {"codex", "claude"}
    assert "pandas" not in {d.name.lower() for d in request.expected_dependency_versions}


@pytest.mark.parametrize("field,value", [
    ("pandas_native_evaluator_image_content_id", "sha256:" + "0" * 64),
    ("parent_solver_image_content_id", "sha256:" + "0" * 64),
    ("pandas_native_upstream_revision", "0" * 40),
    ("pandas_native_module_count", 43),
    ("pandas_extracted_files_sha256", "missing"),
])
def test_pandas_admission_rejects_wrong_provenance(tmp_path, field, value):
    lock, path = _lock(tmp_path)
    lock[field] = value
    path.write_text(json.dumps(lock))
    with pytest.raises(ValueError, match="Pandas"):
        probe_solver_admission_request(path)


def test_pandas_admission_rejects_intact_project_or_changed_dependency(tmp_path):
    lock, path = _lock(tmp_path)
    lock["dependency_versions"].append({"name": "pandas", "version": "1"})
    path.write_text(json.dumps(lock))
    with pytest.raises(ValueError, match="candidate"):
        probe_solver_admission_request(path)
    lock["dependency_versions"] = [d for d in lock["dependency_versions"] if d["name"] not in {"pandas", "numpy"}]
    path.write_text(json.dumps(lock))
    with pytest.raises(ValueError, match="dependencies"):
        probe_solver_admission_request(path)


def test_fallback_never_provides_top_level_package_or_missing_python_methods(tmp_path, monkeypatch):
    monkeypatch.setattr(probe_pandas_native, "NATIVE_ROOT", tmp_path)
    monkeypatch.setitem(sys.modules, "pandas", ModuleType("pandas"))
    finder = probe_pandas_native.PandasNativeFallback()
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "groupby.py").write_text("SOLUTION = True")
    assert finder.find_spec("pandas") is None
    assert finder.find_spec("pandas.core.groupby") is None
    assert finder.find_spec("numpy.core") is None


def test_fallback_resolves_only_extension_or_version_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(probe_pandas_native, "NATIVE_ROOT", tmp_path)
    monkeypatch.setitem(sys.modules, "pandas", ModuleType("pandas"))
    (tmp_path / "_libs").mkdir()
    native = tmp_path / "_libs" / ("lib" + importlib.machinery.EXTENSION_SUFFIXES[0])
    native.write_bytes(b"extension-test-placeholder")
    version = tmp_path / "_version_meson.py"
    version.write_text("__version__ = 'fixture'")
    finder = probe_pandas_native.PandasNativeFallback()
    assert finder.find_spec("pandas._libs.lib").origin == str(native)
    assert finder.find_spec("pandas._version_meson").origin == str(version)


def test_runtime_extraction_rejects_unexpected_native_payload_count(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.memory_probe_pandas_solver_image.extract_runtime.DEPENDENCIES", {})
    native = tmp_path / "native"
    native.mkdir()
    (native / "__init__.py").write_text("SOLUTION = True")
    with pytest.raises(ValueError, match="native module count"):
        extract(tmp_path / "site", native, tmp_path / "out")
    assert not (tmp_path / "out" / "native" / "pandas" / "__init__.py").exists()
