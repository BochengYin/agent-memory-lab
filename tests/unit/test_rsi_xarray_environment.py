"""No-provider checks for the isolated historical xarray environment builder."""
import json
from pathlib import Path
import subprocess

import pytest

from tools.rsi_memory_study import xarray_environment as environment


@pytest.mark.parametrize("candidate,arguments,expected", [
    (True, ("-m", "pytest", "-q"), "PY310 -m pytest -q"),
    (True, ("-c", "print(1)"), "PY310 -c print(1)"),
    (False, ("-c", "print(1)"), "PY311 -c print(1)"),
])
def test_default_python_routes_candidate_tools_but_keeps_admission_interpreter(tmp_path, candidate, arguments, expected):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    if candidate:
        (workspace / "xarray").mkdir()
        (workspace / "xarray/__init__.py").touch()
    wrapper = tmp_path / "python"
    wrapper.write_text(environment.DEFAULT_PYTHON_WRAPPER.replace(
        "/workspace", str(workspace)).replace(
        "exec /usr/local/bin/python3.10", "exec /bin/echo PY310").replace(
        "exec /usr/bin/python3", "exec /bin/echo PY311"))
    result = subprocess.run(("sh", str(wrapper), *arguments), cwd=tmp_path,
                            capture_output=True, text=True, check=True)
    assert result.stdout.strip() == expected


def test_sanitizer_removes_editable_source_without_copying_a_repository(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    repository = tmp_path / "source"
    repository.mkdir()
    for name in ("xarray", "xarray-0.0.0.dist-info"):
        (site / name).mkdir()
        (site / name / "source.py").write_text("private_candidate_must_be_removed")
    (site / "__editable___xarray_finder.py").write_text("mapping = '/app/code/xarray'")
    (site / "source.pth").write_text("/app/code")
    (site / "normal.pth").write_text("import os")
    (site / "pandas").mkdir()
    program = environment.SANITIZER.replace(
        "'/usr/local/lib/python3.10/site-packages'", repr(str(site))).replace(
        "shutil.rmtree('/app/code')", "shutil.rmtree(" + repr(str(repository)) + ")")
    exec(program, {})
    assert sorted(path.name for path in site.iterdir()) == ["normal.pth", "pandas"]
    assert not repository.exists()
    assert "COPY --from=dependencies /usr/local/ /opt/xarray-python310/" in environment.DOCKERFILE
    assert "COPY ." not in environment.DOCKERFILE
    assert "/app/code" not in environment.DOCKERFILE


def test_builder_rejects_wrong_parent_before_docker_or_output(tmp_path, monkeypatch):
    lock = tmp_path / "wrong.json"
    lock.write_text(json.dumps({"image_content_id": "sha256:" + "0" * 64}))
    monkeypatch.setattr(environment, "_docker", lambda *args, **kwargs: pytest.fail("Docker must not be called"))
    with pytest.raises(ValueError, match="exact dependency-ready solver parent"):
        environment.build_environment(tmp_path / "output", lock)
    assert not (tmp_path / "output").exists()


def test_start_timeout_cleans_only_the_owned_created_container(monkeypatch):
    identity, calls = {}, []
    container_id = "a" * 64

    def fake_run(arguments, **kwargs):
        calls.append(arguments)
        if arguments[1] == "create":
            label = arguments[arguments.index("--label") + 1]
            identity["value"] = label.split("=", 1)[1]
            return subprocess.CompletedProcess(arguments, 0, container_id, "")
        if arguments[1] == "start":
            raise subprocess.TimeoutExpired(arguments, 1)
        if arguments[1] == "inspect" and kwargs.get("text"):
            return subprocess.CompletedProcess(arguments, 0, container_id + " " + identity["value"], "")
        if arguments[1] == "rm":
            assert arguments[-1] == container_id
            return subprocess.CompletedProcess(arguments, 0, b"", b"")
        return subprocess.CompletedProcess(arguments, 1, b"", b"Error: No such object")

    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    result = environment.owned_probe("sha256:" + "b" * 64, "print('{}')")
    assert result["exception_type"] == "TimeoutExpired"
    assert result["cleanup_proven"] is True
    create = calls[0]
    assert create[create.index("--network") + 1] == "none"
    assert "--read-only" in create and "--pull=never" in create


def test_cleanup_refuses_another_owners_container(monkeypatch):
    calls = []

    def fake_run(arguments, **kwargs):
        calls.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, "a" * 64 + " different-owner", "")

    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    assert environment._remove_owned("shared-container", "our-owner") is False
    assert len(calls) == 1 and calls[0][1] == "inspect"
