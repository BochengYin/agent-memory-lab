from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tools.personal_memory import mechanism_environment_bindings as binding
from tools.personal_memory.mechanism_protocol_bindings import ProtocolBindings
from tools.memory_rule_search import repo_matrix_solvers
from tools.memory_rule_search.repo_eval import _permission_options


def _manifest(tmp_path):
    capsule = tmp_path / "public-dependencies"
    capsule.mkdir()
    package = capsule / "public_dependency.py"
    package.write_text("VALUE = 1\n")
    value = {
        "schema": "personal-memory/xarray-solver-environment/v1",
        "python_path": "/public/python3.11",
        "capsule_path": str(capsule),
        "file_pins": {str(package): hashlib.sha256(package.read_bytes()).hexdigest()},
        "environment_variables": {"PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"},
        "native_permission_options": [*_permission_options(), "-c", 'public_runtime="read"'],
        "check_sandbox_prefix": ["local-checker", "--cd", "{workspace}"],
    }
    path = tmp_path / "environment.json"
    path.write_text(json.dumps(value))
    return path, value


def test_operational_equipment_is_common_and_preserves_original_protocol_and_memory(tmp_path):
    manifest, value = _manifest(tmp_path)
    proposal = (
        Path(__file__).resolve().parents[2]
        / "experiment_plans/rsi-memory-v1/mechanism-protocol-20261127/candidate-protocol.txt"
    ).read_text(encoding="utf-8")
    for protocol in ("", proposal):
        new = binding.EnvironmentBindings(protocol, tmp_path / "evidence", environment_manifest=manifest)
        previous = ProtocolBindings(protocol, tmp_path / "previous")
        for role in ("implementation", "review"):
            for memory in ("", "ORIGINAL_CARD_UNCHANGED"):
                actual = new.role_prompt("PUBLIC_TASK_UNCHANGED", role, memory)
                common = "\n\nCommon execution equipment:\n" + binding.operational_instructions(value)
                assert actual.count(common) == 1
                assert actual.replace(common, "", 1) == previous.role_prompt("PUBLIC_TASK_UNCHANGED", role, memory)


def test_native_permission_and_python_configuration_keep_original_auth_home(tmp_path, monkeypatch):
    manifest, value = _manifest(tmp_path)
    new = binding.EnvironmentBindings("", tmp_path / "evidence", environment_manifest=manifest)
    observed = {}

    def fake_run(arguments, **kwargs):
        observed.update(arguments=arguments, **kwargs)
        return "ACTUAL_CALL_SENTINEL"

    monkeypatch.setattr(repo_matrix_solvers, "_run", fake_run)
    arguments = repo_matrix_solvers.command("codex")
    original = {"HOME": "/unchanged-native-auth-home", "PATH": "/prior/path"}
    assert new._configured_run(arguments, cwd=tmp_path, environment=original, seconds=3) == "ACTUAL_CALL_SENTINEL"
    options = value["native_permission_options"]
    assert observed["arguments"][3:3 + len(options)] == options
    assert observed["arguments"][3 + len(options):] == arguments[3 + len(_permission_options()):]
    assert observed["environment"]["HOME"] == original["HOME"]
    assert "CODEX_HOME" not in observed["environment"]
    assert observed["environment"]["PYTHONPATH"] == str(tmp_path) + ":" + value["capsule_path"]
    assert original == {"HOME": "/unchanged-native-auth-home", "PATH": "/prior/path"}


def test_runtime_guard_detects_changed_and_injected_public_dependencies(tmp_path):
    _, value = _manifest(tmp_path)
    assert binding.verify_environment(value)
    injected = Path(value["capsule_path"]) / "unexpected.py"
    injected.write_text("SHADOWED = True\n")
    with pytest.raises(ValueError, match="inventory changed"):
        binding.verify_environment(value)
    injected.unlink()
    next(iter(map(Path, value["file_pins"]))).write_text("VALUE = 2\n")
    with pytest.raises(ValueError, match="dependency changed"):
        binding.verify_environment(value)


def test_complete_local_records_do_not_inherit_previous_1024_byte_summary_limit(tmp_path):
    record = tmp_path / "record.json"
    data = {"full": "x" * 9000}
    record.write_text(json.dumps(data))
    record.chmod(0o600)
    observed, digest = binding._local_record(record)
    assert observed == data
    assert digest == hashlib.sha256(record.read_bytes()).hexdigest()
    record.chmod(0o644)
    with pytest.raises(ValueError, match="unsafe"):
        binding._local_record(record)


def test_role_uses_canonical_workspace_for_sandbox_and_imports(tmp_path, monkeypatch):
    manifest, _ = _manifest(tmp_path)
    real = tmp_path / "public-repository"
    real.mkdir()
    alias = tmp_path / "repository-alias"
    alias.symlink_to(real, target_is_directory=True)
    observed = {}

    class CaptureSession:
        def __init__(self, workspace, evidence, python, prefix, role, **kwargs):
            observed.update(workspace=workspace, prefix=prefix, **kwargs)

        def start(self):
            raise RuntimeError("STOP_BEFORE_NATIVE_CALL")

    monkeypatch.setattr(binding, "ValidationSession", CaptureSession)
    new = binding.EnvironmentBindings("", tmp_path / "evidence", environment_manifest=manifest)
    with pytest.raises(RuntimeError, match="STOP_BEFORE_NATIVE_CALL"):
        new.run_role("codex", alias, "PUBLIC", "implementation", "", 1)
    assert observed["workspace"] == real.resolve()
    assert observed["prefix"][-1] == str(real.resolve())
    assert observed["environment_override"]["PYTHONPATH"].split(":")[0] == str(real.resolve())
