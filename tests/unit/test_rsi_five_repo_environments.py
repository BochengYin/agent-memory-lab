from pathlib import Path
from types import SimpleNamespace
import json
import subprocess
import sys

import pytest

from tools.five_repo_solver_images import rsi_five_native as runtime
from tools.rsi_memory_study.five_repo_environments import junit_numeric_counts, outer_pytest_junit_command
from tools.five_repo_solver_images.astropy_pytest_plugins import pytest_arguments, PLUGINS


def test_generated_pytest_version_has_normal_parent_namespace_binding(tmp_path):
    candidate = tmp_path / "candidate"
    package = candidate / "src/_pytest"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("from ._version import version as __version__\n")
    script = """from pathlib import Path
import sys
from tools.five_repo_solver_images import rsi_five_native as runtime
root=Path(sys.argv[1]); real_path=Path
runtime.ROOT=root
runtime.REGISTRY=root/'no-registry'
runtime.Path=lambda value:root/'temporary-distribution' if value=='/tmp/new-five-pytest-metadata' else real_path(value)
runtime.registered_pytest_metadata=lambda:{'version':'5.4.0.dev0','build_input_sha256':'a'*64}
runtime.install()
import _pytest
assert _pytest._version is sys.modules['_pytest._version']
assert _pytest._version.version == _pytest.__version__ == '5.4.0.dev0'
"""
    result = subprocess.run([sys.executable, "-c", script, str(candidate)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_astropy_plugins_use_finite_entrypoint_names_and_honor_explicit_policy():
    supplied = ["-m", "pytest", "-p", "no:pytest_doctestplus", "-ppytest_mock", "-p", "no:pytest_cov.plugin", "test_public.py"]
    result = pytest_arguments(supplied)
    assert result.count("pytest_mock") == 0  # supplied compact flag stays intact
    assert result.count("pytest_doctestplus") == 0
    assert result.count("pytest_cov") == 0
    assert result[-len(supplied[2:]):] == supplied[2:]
    assert set(result[3:-(len(supplied)-2):2]) <= {name for name, _ in PLUGINS}
    assert pytest_arguments(["-c", "print(1)"]) == ["-c", "print(1)"]


@pytest.mark.parametrize("value", [None, "None", "", "unknown", "3.5", "3.8.0", "5.3", "5.3.dev694+g2869ba2e7"])
def test_public_or_dataset_label_cannot_guess_native_metadata_version(value):
    with pytest.raises(ValueError):
        runtime.generated_version(value, "a" * 40)


def test_verified_scm_version_is_preserved_exactly():
    assert runtime.generated_version(None, "a" * 40, "5.3.dev694+g2869ba2e7") == "5.3.dev694+g2869ba2e7"
    assert runtime.generated_version("3.6", "a" * 40, "3.7.0.dev342+gaf39f1edf") == "3.7.0.dev342+gaf39f1edf"


def test_native_builder_rejects_implicit_dataset_version_before_resources(tmp_path):
    from tools.rsi_memory_study.five_repo_environments import build_native_base
    output = tmp_path / "build"
    with pytest.raises(ValueError, match="explicit source-derived"):
        build_native_base("matplotlib", "unused", tmp_path, output, "a" * 40,
            public_version="3.5", generated_version=None)
    assert not output.exists()


@pytest.mark.parametrize("matching_helper", [True, False])
def test_native_builder_verifies_site_bootstrap_before_compiling(tmp_path, monkeypatch, matching_helper):
    from tools.rsi_memory_study import five_repo_environments as producer
    monkeypatch.setattr(producer, "ROOT", tmp_path)
    calls = []
    helper = producer.TOOL / "rsi_five_native.py"
    def owned(image, arguments, output, **kwargs):
        output.mkdir(parents=True)
        calls.append((arguments, kwargs))
        assert arguments[:4] == ["/usr/bin/env", "PYTHONPATH=/opt/new-five-runtime", "/usr/local/bin/python3.9", "-B"]
        assert (helper, "/opt/new-five-runtime/rsi_five_native.py", True) in kwargs["mounts"]
        record = {"exit_code": 0, "cleanup_proven": True}
        if len(calls) == 1:
            assert arguments[4] == "-c"
            record["numeric_result"] = {"helper_file": "/opt/new-five-runtime/rsi_five_native.py",
                "helper_sha256": producer.sha(helper.read_bytes()) if matching_helper else "0" * 64,
                "actual_python_version": "3.9.23"}
        else:
            assert arguments[4] == "/opt/new-five-runtime/native_build.py"
            assert arguments[arguments.index("--generated-version") + 1] == "3.6.0.dev2718+g33a059971"
            destination = output.parent / "native/cache"
            destination.mkdir()
            (destination / "native-manifest.json").write_text(json.dumps({"native_file_count": 9, "native_input_sha256": "a" * 64}))
        (output / "receipt.json").write_text(json.dumps(record))
        return record
    monkeypatch.setattr(producer, "owned_run", owned)
    result = producer.build_native_base("matplotlib", "unused", tmp_path, tmp_path / "build", "a" * 40,
        public_version="3.5", generated_version="3.6.0.dev2718+g33a059971")
    assert result["explicit_source_version"] == "3.6.0.dev2718+g33a059971"
    if matching_helper:
        assert result["status"] == "BUILT" and len(calls) == 2
    else:
        assert result["status"] == "BLOCKED" and len(calls) == 1
        assert result["compiler_started"] is False


def test_controlled_junit_counts_never_export_case_names_or_private_prose():
    raw = b'''<testsuites><testsuite tests="99"><testcase name="private-node-id"><failure message="private failure">private body</failure></testcase><testcase name="another-private-case"/><testcase name="skip"><skipped/></testcase></testsuite></testsuites>'''
    result = junit_numeric_counts(raw)
    assert result["testcase_count"] == 3
    assert result["executed"] == 2
    assert result["passed"] == result["failures"] == result["skipped"] == 1
    assert result["errors"] == 0
    assert not any("private" in str(value) for value in result.values())


def test_all_skipped_junit_never_becomes_an_executed_positive_control():
    result = junit_numeric_counts(b'<testsuite tests="1"><testcase><skipped/></testcase></testsuite>')
    assert result["testcase_count"] == result["skipped"] == 1
    assert result["executed"] == result["passed"] == 0


def test_junit_instrumentation_changes_only_outer_argv_and_never_child_environment(tmp_path):
    original = ("docker", "create", "--name", "owned", "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
                "image@sha256:abc", "python", "-m", "pytest", "-q", "public_test.py")
    actual = outer_pytest_junit_command(original, tmp_path, "/rsi-qualification-junit/public.xml")
    assert "--junitxml=/rsi-qualification-junit/public.xml" in actual
    assert not any("RSI_QUALIFICATION_JUNIT" in argument for argument in actual)
    start = actual.index("python")
    assert actual[start:] == ("python", "-m", "pytest", "--junitxml=/rsi-qualification-junit/public.xml", "-q", "public_test.py")
    assert [actual[i + 1] for i, item in enumerate(actual[:-1]) if item == "--env"] == ["PYTEST_DISABLE_PLUGIN_AUTOLOAD=1"]


@pytest.mark.parametrize("raw", [
    b'<testsuite><testcase><failure/><skipped/></testcase></testsuite>',
    b'<!DOCTYPE x [<!ENTITY x "private">]><testsuite/>',
])
def test_ambiguous_or_entity_bearing_junit_is_rejected(raw):
    with pytest.raises(ValueError):
        junit_numeric_counts(raw)


def test_python_candidate_changes_do_not_reuse_python_from_native_cache(tmp_path):
    (tmp_path / "algorithm.pyx").write_text("def f(): return 1\n")
    (tmp_path / "api.py").write_text("def f(): return 2\n")
    before = runtime.native_inputs(tmp_path)
    (tmp_path / "api.py").write_text("def f(): return 999\n")
    assert runtime.native_inputs(tmp_path) == before
    assert set(before) == {"algorithm.pyx"}


@pytest.mark.parametrize("timed_out", [False, True])
def test_changed_compiled_source_refuses_old_binary_and_builds_current_candidate(tmp_path, monkeypatch, timed_out):
    source = tmp_path / "candidate"
    source.mkdir()
    (source / "algorithm.pyx").write_text("def f(): return 1\n")
    original = runtime.native_inputs(source)
    registry = [{"native_input_sha256": runtime.fingerprint(original),
                 "native_inputs": original, "directory": "old-base"}]
    (source / "algorithm.pyx").write_text("def f(): return 2\n")
    calls = []
    def run(arguments, **kwargs):
        calls.append(arguments)
        assert kwargs["timeout"] == 120
        if timed_out:
            raise runtime.subprocess.TimeoutExpired(arguments, 120)
        return SimpleNamespace(returncode=1)
    real_path = Path
    def path(value):
        return tmp_path / "rebuild" if value == "/rsi-native-build/new-five-native-rebuild" else real_path(value)
    monkeypatch.setattr(runtime, "Path", path)
    monkeypatch.setattr(runtime.subprocess, "run", run)
    finder = runtime.NativeFinder(source, "sklearn", registry)
    with pytest.raises(RuntimeError, match="stale.*binaries were refused"):
        finder._resolve()
    assert len(calls) == 1
    assert calls[0][calls[0].index("--source") + 1] == str(source)
    assert finder.native_root is None


def test_authoritative_test_overlay_does_not_change_native_input_binding(tmp_path):
    (tmp_path / "algorithm.pyx").write_text("def f(): return 1\n")
    before = runtime.native_inputs(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/setup.py").write_text("raise RuntimeError('private fixture')\n")
    assert runtime.native_inputs(tmp_path) == before


@pytest.mark.parametrize("modern_dependency,expected", [(True, "2.12.2"), (False, "2.11.6")])
def test_pylint_primary_pyproject_dependency_overrides_stale_setup_cfg(tmp_path, monkeypatch, modern_dependency, expected):
    candidate = tmp_path / "candidate"
    (candidate / "pylint").mkdir(parents=True)
    (candidate / "pylint/__init__.py").write_text("")
    (candidate / "setup.cfg").write_text("[options]\ninstall_requires = astroid>=2.11.6,<=2.12.0-dev0\n")
    (candidate / "pyproject.toml").write_text('[project]\ndependencies=["astroid>=2.12.2,<=2.14.0-dev0"]\n' if modern_dependency else "[tool.black]\nline-length=88\n")
    prefixes = tmp_path / "astroid-prefixes"
    for version in ("2.11.6", "2.12.2"):
        (prefixes / version / "astroid").mkdir(parents=True)
        (prefixes / version / "astroid/__init__.py").write_text("")
    real_path = Path
    monkeypatch.setattr(runtime, "ROOT", candidate)
    monkeypatch.setattr(runtime, "REGISTRY", tmp_path / "no-native-registry.json")
    monkeypatch.setattr(runtime, "Path", lambda value: prefixes if value == "/opt/new-five-astroid" else real_path(value))
    monkeypatch.setattr(runtime.sys, "path", list(runtime.sys.path))
    runtime.install()
    assert runtime.sys.path[0] == str(prefixes / expected)
