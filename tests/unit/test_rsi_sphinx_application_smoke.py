"""Provider-free behavioral checks for the generic Sphinx application probe."""
import importlib
import hashlib
import inspect
import io
import json
from pathlib import Path
import sys
import types

import pytest

from tools.rsi_memory_study import prepare_multirepo as prepare


@pytest.fixture
def application_environment(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    source = workspace / "sphinx"
    (source / "ext").mkdir(parents=True)
    modules = {}
    for name, relative in (("sphinx", "__init__.py"),
                           ("sphinx.application", "application.py"),
                           ("sphinx.ext", "ext/__init__.py"),
                           ("sphinx.ext.autodoc", "ext/autodoc.py")):
        module = types.ModuleType(name)
        module.__file__ = str(source / relative)
        Path(module.__file__).touch()
        modules[name] = module
        monkeypatch.setitem(sys.modules, name, module)
    modules["sphinx"].__version__ = "3.0.0"
    state = {"calls": [], "behavior": "success", "roots": []}

    class Application:
        def __init__(self, srcdir, confdir, outdir, doctreedir, buildername,
                     *, status, warning, freshenv, warningiserror):
            docs, html, doctrees = (Path(path).resolve() for path in (srcdir, outdir, doctreedir))
            root = docs.parent
            assert root.is_relative_to(Path("/tmp").resolve())
            assert not root.is_relative_to(workspace)
            assert docs == Path(confdir).resolve() and html.parent == doctrees.parent == root
            assert buildername == "html" and freshenv is True and warningiserror is True
            assert isinstance(status, io.StringIO) and isinstance(warning, io.StringIO)
            self.html, self.warning, self.status = html, warning, status
            self.statuscode = 0
            state["roots"].append(root)
            state["calls"].append("application")
            config = {}
            exec(compile((docs / "conf.py").read_text(), str(docs / "conf.py"), "exec"), config)
            assert config["extensions"] == ["sphinx.ext.autodoc"]
            assert config["html_theme"] == "basic" and config["master_doc"] == "index"
            assert ".. automodule:: aml_public_smoke_module" in (docs / "index.rst").read_text()
            self.module = importlib.import_module("aml_public_smoke_module")
            assert self.module.public_identity(17) == 17
            if state["behavior"] == "constructor_failure":
                raise ImportError("controlled public dependency failure")

        def build(self, *, force_all):
            assert force_all is True
            state["calls"].append("build")
            print("incidental public build output")
            self.status.write("generic public build completed")
            if state["behavior"] == "build_failure":
                raise ValueError("controlled build failure")
            if state["behavior"] == "system_exit":
                raise SystemExit(3)
            if state["behavior"] == "warning":
                self.warning.write("public autodoc dependency warning")
            if state["behavior"] == "bad_status":
                self.statuscode = 1
            self.html.mkdir()
            text = inspect.getdoc(self.module)
            if state["behavior"] != "missing_member":
                text += inspect.getdoc(self.module.public_identity)
            (self.html / "index.html").write_text("<html>" + text + "</html>")

    modules["sphinx.application"].Sphinx = Application
    monkeypatch.chdir(workspace)
    monkeypatch.setattr(sys, "version_info", (3, 9, 25, "final", 0))
    monkeypatch.delitem(sys.modules, "aml_public_smoke_module", raising=False)
    yield workspace, modules, state
    sys.modules.pop("aml_public_smoke_module", None)


def run_script(workspace, capsys):
    original_path = list(sys.path)
    program = prepare._sphinx_smoke_script(workspace)
    exec(compile(program, "<generic-public-sphinx-smoke>", "exec"), {})
    output = capsys.readouterr()
    assert not output.err
    # A single complete JSON result also proves incidental build prints did
    # not contaminate owned_probe's json.loads(stdout) transport contract.
    result = json.loads(output.out)
    assert sys.path == original_path
    return result


@pytest.mark.parametrize("version", ["3.0.0", "3.3.1", "3.4.3", "3.5.4", "4.0.3", "4.1.2", "5.2.3", "7.2.6"])
def test_public_application_builds_autodoc_and_cleans_owned_tree(application_environment, capsys, version):
    workspace, modules, state = application_environment
    modules["sphinx"].__version__ = version
    result = run_script(workspace, capsys)
    assert result["ok"] is True and result["version"] == version
    assert state["calls"] == ["application", "build"]
    assert result["builder"] == "html" and result["html_bytes"] > 0
    assert result["autodoc_module_rendered"] is result["autodoc_member_rendered"] is True
    assert result["build_statuscode"] == 0 and not result["warning_output"]
    assert "incidental public build output" in result["incidental_output"]
    assert result["temporary_tree_removed"] is True
    assert all(not path.exists() for path in state["roots"])
    assert sorted(path.relative_to(workspace).as_posix() for path in workspace.rglob("*") if path.is_file()) == [
        "sphinx/__init__.py", "sphinx/application.py", "sphinx/ext/__init__.py", "sphinx/ext/autodoc.py"]


@pytest.mark.parametrize("failure", ["constructor_failure", "build_failure", "system_exit", "warning", "bad_status", "missing_member"])
def test_functional_failure_is_not_import_success_and_still_cleans(application_environment, capsys, failure):
    workspace, _modules, state = application_environment
    state["behavior"] = failure
    result = run_script(workspace, capsys)
    assert result["ok"] is False and result["exception_type"]
    assert result["temporary_tree_removed"] is True
    assert state["roots"] and all(not path.exists() for path in state["roots"])


def test_installed_sphinx_is_rejected_before_any_application(application_environment, tmp_path, capsys):
    workspace, modules, state = application_environment
    installed = tmp_path / "installed.py"
    installed.touch()
    modules["sphinx.ext.autodoc"].__file__ = str(installed)
    result = run_script(workspace, capsys)
    assert result["ok"] is False and result["exception_type"] == "AssertionError"
    assert "must import from candidate workspace" in result["error"]
    assert state["calls"] == []


def test_wrong_python_is_rejected_before_any_application(application_environment, monkeypatch, capsys):
    workspace, _modules, state = application_environment
    monkeypatch.setattr(sys, "version_info", (3, 11, 0, "final", 0))
    result = run_script(workspace, capsys)
    assert result["ok"] is False and "Python 3.9" in result["error"]
    assert state["calls"] == []


def test_production_sphinx_script_uses_fixed_workspace_and_other_repo_script_is_unchanged():
    assert prepare.smoke_script("sphinx") == prepare._sphinx_smoke_script("/workspace")
    for repo, digest in {
        "sympy": "7ba2ff8378eabd31ef5f4058dfaa99ddc8c688ad0bb4f76e487751f48f74f73c",
        "pandas": "2a8a5daaabd1f0f894c0f62494a26101f7a66b7720dad52b7cb35777cbdc0bb6",
        "xarray": "3308562f1735863a759ffe6af23dbd3414ea4dee76dbb40acb63210557c68437",
    }.items():
        assert hashlib.sha256(prepare.smoke_script(repo).encode()).hexdigest() == digest
