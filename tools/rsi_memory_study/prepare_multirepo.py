"""Provider-free initial snapshots and real solver-image import checks.

No reference solution or agent is used. Initial target/regression verdicts are
observations: a pristine regression FAIL is not an agent-introduced regression.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.memory_probe_application import _write_json
from agent_memory_lab.experiment_orchestrator.memory_probe_environment import admit_probe_solver_image
from tools.rsi_memory_study.multirepo_inventory import ROOT, REPO_IDS, SCENARIO_ROOT, repo_spec, verify_repo_files
from tools.rsi_memory_study.qualify import qualify_task
from tools.rsi_memory_study.run_sequence import file_sha
from tools.rsi_memory_study.xarray_environment import owned_probe


_SPHINX_APPLICATION_SMOKE = r'''
import contextlib, importlib, io, json, pathlib, sys, tempfile
result = {'ok': False, 'contract': 'minimal-html-autodoc/v1'}
status, warnings, incidental = io.StringIO(), io.StringIO(), io.StringIO()
temporary_root = None
original_sys_path = list(sys.path)
try:
    with contextlib.redirect_stdout(incidental), contextlib.redirect_stderr(incidental):
        assert sys.version_info[:2] == (3, 9), 'Python 3.9 is required'
        workspace = pathlib.Path(__WORKSPACE_PATH_LITERAL__).resolve(strict=True)
        assert pathlib.Path.cwd().resolve() == workspace, 'probe must run in candidate workspace'
        sphinx = importlib.import_module('sphinx')
        application = importlib.import_module('sphinx.application')
        autodoc = importlib.import_module('sphinx.ext.autodoc')
        sources = {}
        for name, module in (('sphinx', sphinx), ('application', application), ('autodoc', autodoc)):
            source = pathlib.Path(module.__file__).resolve(strict=True)
            assert source.is_relative_to(workspace), name + ' must import from candidate workspace'
            sources[name] = str(source)
        result.update(source=sources['sphinx'], source_modules=sources,
                      version=str(sphinx.__version__), python=sys.version.split()[0],
                      executable=sys.executable, workspace=str(workspace))
        with tempfile.TemporaryDirectory(prefix='aml-sphinx-public-smoke-', dir='/tmp') as owned:
            temporary_root = pathlib.Path(owned)
            docs, modules = temporary_root / 'docs', temporary_root / 'modules'
            docs.mkdir()
            modules.mkdir()
            (modules / 'aml_public_smoke_module.py').write_text(
                '\"\"\"AML_AUTODOC_MODULE_MARKER.\"\"\"\n'
                'def public_identity(value):\n'
                '    \"\"\"AML_AUTODOC_FUNCTION_MARKER.\"\"\"\n'
                '    return value\n', encoding='utf-8')
            (docs / 'conf.py').write_text(
                'import sys\nsys.path.insert(0, ' + repr(str(modules)) + ')\n'
                "project = 'Generic public application probe'\n"
                "extensions = ['sphinx.ext.autodoc']\n"
                "master_doc = 'index'\nhtml_theme = 'basic'\n"
                "exclude_patterns = []\nhtml_static_path = []\n", encoding='utf-8')
            (docs / 'index.rst').write_text(
                'Generic public application probe\n================================\n\n'
                '.. automodule:: aml_public_smoke_module\n   :members:\n', encoding='utf-8')
            html, doctrees = temporary_root / 'html', temporary_root / 'doctrees'
            app = application.Sphinx(str(docs), str(docs), str(html), str(doctrees), 'html',
                status=status, warning=warnings, freshenv=True, warningiserror=True)
            app.build(force_all=True)
            assert app.statuscode == 0, 'Sphinx build did not succeed'
            assert not warnings.getvalue().strip(), 'Sphinx emitted build warnings'
            rendered = (html / 'index.html').read_text(encoding='utf-8')
            assert 'AML_AUTODOC_MODULE_MARKER' in rendered, 'autodoc module content absent'
            assert 'AML_AUTODOC_FUNCTION_MARKER' in rendered, 'autodoc member content absent'
            result.update(builder='html', html_bytes=len(rendered.encode('utf-8')),
                          autodoc_module_rendered=True, autodoc_member_rendered=True,
                          build_statuscode=app.statuscode)
        result['ok'] = True
except (Exception, SystemExit) as error:
    result.update(exception_type=type(error).__name__, error=str(error)[:2000],
                  missing_module=getattr(error, 'name', None) if isinstance(error, ModuleNotFoundError) else None)
finally:
    sys.path[:] = original_sys_path
    result['temporary_tree_removed'] = temporary_root is not None and not temporary_root.exists()
    result['ok'] = result['ok'] and result['temporary_tree_removed']
    result['warning_output'] = warnings.getvalue()[-2000:]
    result['status_output'] = status.getvalue()[-2000:]
    result['incidental_output'] = incidental.getvalue()[-2000:]
print(json.dumps(result, sort_keys=True))
'''


def _sphinx_smoke_script(workspace="/workspace"):
    """Build generic public docs; alternate workspace supports no-Docker fakes."""
    return _SPHINX_APPLICATION_SMOKE.replace("__WORKSPACE_PATH_LITERAL__", repr(str(workspace)))


def smoke_script(repo):
    if repo == "sphinx":
        return _sphinx_smoke_script()
    expected = (3, 11) if repo == "pandas" else (3, 10) if repo == "xarray" else (3, 9)
    return "\n".join((
        "import importlib,json,sys,pathlib",
        "result={'ok':False}",
        "try:",
        f" assert sys.version_info[:2] == {expected!r}",
        f" m=importlib.import_module({repo!r})",
        " source=str(pathlib.Path(m.__file__).resolve())",
        " assert source.startswith('/workspace/')",
        " result.update(source=source,version=str(getattr(m,'__version__','unknown')),python=sys.version.split()[0])",
        # FeatureBench removes production APIs in the pristine task. An
        # aggregate such as sum() can depend on one of those missing APIs;
        # check import/ABI and construction without solving that task here.
        " " + ("native=importlib.import_module('pandas._libs.interval'); import numpy; "
                "assert str(native.__file__).endswith('.so'); "
                "assert m.DataFrame({'a':[1,2]}).shape == (2,1); "
                "result.update(native_extension=str(native.__file__),numpy=numpy.__version__)" if repo == "pandas" else
                "assert int(m.DataArray([1,2]).sum().item()) == 3" if repo == "xarray" else
                "assert m.Symbol('x') + 0 == m.Symbol('x')" if repo == "sympy" else
                "import docutils,jinja2"),
        " result['ok']=True",
        "except Exception as error:",
        " result.update(exception_type=type(error).__name__,missing_module=getattr(error,'name',None) if isinstance(error,ModuleNotFoundError) else None)",
        "print(json.dumps(result,sort_keys=True))", ""))


def prepare_repo(output, spec):
    inventory = verify_repo_files(spec)
    output.mkdir(parents=True, exist_ok=False)
    _write_json(output / "inventory.json", inventory)
    image = admit_probe_solver_image(output / "solver-admission", lock_path=ROOT / spec.solver_lock_path)
    # The trusted admission contains a private capability token and Path
    # objects. Persist only its ordinary, observed public image evidence.
    _write_json(output / "solver-admission.json", {
        "image_reference": image.image_reference, "image_content_id": image.image_content_id,
        "platform": image.platform, "python_version": image.python_version, "node_version": image.node_version,
        "cli_versions": [{"cli_id": c.cli_id, "executable_path": str(c.executable_path), "version": c.version}
                         for c in image.cli_versions],
        "dependency_versions": [asdict(d) for d in image.dependency_versions]})
    builder = None
    if spec.catalog_mode == "task-environment":
        from tools.rsi_memory_study.task_environment import verify_task_environment, _build_catalog
        pin = {"path": spec.task_environment_manifest_path, "sha256": spec.task_environment_manifest_sha256}
        proof = verify_task_environment(ROOT, pin, expected_scenario_id=spec.scenario_id)
        _write_json(output / "task-environment-admission.json", proof)
        builder = lambda catalog, original_id, projection: _build_catalog(
            catalog, original_id, projection, proof["core"], image)
    results = []
    for task in spec.task_ids:
        folder = output / task
        baseline = qualify_task(spec.scenario_id, task, folder,
            scenario_root=ROOT / SCENARIO_ROOT / spec.scenario_id,
            catalog_builder=builder, evaluation_timeout_seconds=180)
        executable = "python3" if spec.repo_id == "pandas" else "python" if spec.repo_id == "xarray" else "python3.9"
        script = smoke_script(spec.repo_id)
        (folder / "public-import-smoke.py").write_text(script)
        smoke = owned_probe(image.image_content_id, script, executable=executable,
            candidate=folder / "candidate", timeout=90, use_entrypoint=spec.repo_id == "xarray")
        _write_json(folder / "public-import-smoke.json", smoke)
        ok = (baseline["status"] == "completed" and baseline["owned_cleanup_proven"] is True
              and smoke.get("cleanup_proven") is True and smoke.get("exit_code") == 0
              and smoke.get("result", {}).get("ok") is True)
        row = {"repo": spec.repo_id, "task_id": task, "ready": ok,
            "initial_target": baseline["partition_statuses"].get("target"),
            "initial_regression": baseline["partition_statuses"].get("regression"),
            "baseline_result": {"path": str((folder / "result.json").relative_to(ROOT)),
                                "sha256": file_sha(folder / "result.json")},
            "solver_smoke": {"path": str((folder / "public-import-smoke.json").relative_to(ROOT)),
                             "sha256": file_sha(folder / "public-import-smoke.json")}}
        results.append(row)
        _write_json(output / "results.json", {"repo_spec": spec.metadata(), "tasks": results})
        print(json.dumps({"preflight_task": task, "repo": spec.repo_id, "ready": ok,
            "initial_partitions": baseline["partition_statuses"], "solver_result": smoke.get("result")}, sort_keys=True), flush=True)
        if not ok:
            _write_json(output / "closure.json", {"status": "ENVIRONMENT_NOT_READY", "repo": spec.repo_id,
                "planned_tasks": len(spec.task_ids), "checked_tasks": len(results), "provider_called": False})
            raise RuntimeError("initial evaluator or public solver import is not ready; do not admit model cells")
    result = {"status": "READY", "repo": spec.repo_id, "planned_tasks": len(spec.task_ids),
        "checked_tasks": len(results), "provider_called": False, "reference_loaded": False,
        "results_sha256": file_sha(output / "results.json"), "inventory_sha256": file_sha(output / "inventory.json"),
        "scope": "Fresh initial fixed evaluations and read-only public import checks; not model or memory-effect evidence"}
    _write_json(output / "closure.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", choices=REPO_IDS)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / "artifacts/rsi-memory-v1"):
        raise ValueError("preflight output must be a new owned study path")
    print(json.dumps(prepare_repo(output, repo_spec(args.repo)), sort_keys=True))


if __name__ == "__main__":
    main()
