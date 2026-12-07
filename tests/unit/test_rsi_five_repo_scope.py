"""Exercise explicit scope extension and configuration without native actors."""
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml

from agent_memory_lab.execution.new_five_pytest_cache import pytest_cache_execution

from tools.rsi_memory_study import five_repo_inventory as extension
from tools.rsi_memory_study import multirepo_inventory as inventory
from tools.rsi_memory_study import run_multirepo as claude
from tools.rsi_memory_study import run_multirepo_codex as codex
from tools.rsi_memory_study.five_repo_qualification import qualification_admission_policy


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(value, sort_keys=True) + "\n").encode()
    path.write_bytes(raw)
    return digest(raw)


@pytest.fixture(autouse=True)
def no_actor(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("scope tests must not run processes, Docker, or native agents")
    monkeypatch.setattr(subprocess, "run", denied)
    monkeypatch.setattr(subprocess, "Popen", denied)
    monkeypatch.setattr(extension, "_active", None)


@pytest.fixture
def scope(tmp_path, monkeypatch):
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    catalog = {"bindings": [{"binding_id": "synthetic-parent", "scenario_id": "unused-parent"}]}
    catalog_sha = write(tmp_path / inventory.CATALOG_PATH, catalog)
    monkeypatch.setattr(inventory, "CATALOG_SHA256", catalog_sha)
    rows = []
    for repo in extension.NEW_REPO_IDS:
        scenario = "swe-context-" + repo + "-online10-v1"
        tasks = tuple("seq-" + str(i) for i in range(1, 11))
        directory = tmp_path / inventory.SCENARIO_ROOT / scenario
        directory.mkdir(parents=True)
        manifest = {"scenario_id": scenario, "code_state_policy": "reset",
                    "coding_tasks": [{"coding_task_id": task} for task in tasks]}
        raw = yaml.safe_dump(manifest).encode()
        (directory / "scenario.yaml").write_bytes(raw)
        for task in tasks:
            path = directory / "public/coding_tasks" / (task + ".md")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("Synthetic public API task " + task)
        image_id = "sha256:" + digest(repo.encode())
        lock_path = "evidence/" + repo + "/solver-image.lock.json"
        lock_sha = write(tmp_path / lock_path, {"image_content_id": image_id, "platform": "linux/arm64"})
        environment_path = "evidence/" + repo + "/environment-manifest.json"
        from tools.rsi_memory_study.task_interpreters import PY39, OBSERVATION_SCHEMA, MODULES
        interpreters = {task: dict(PY39) for task in tasks}
        observed = {}
        for index, task in enumerate(tasks):
            smoke_path = "evidence/" + repo + "/public-" + task + ".json"
            smoke_sha = write(tmp_path / smoke_path, {"image_content_id": image_id, "network": "none",
                "read_only": True, "cleanup_proven": True, "exit_code": 0, "provider_called": False})
            observed[task] = {"base_commit": hashlib.sha1(task.encode()).hexdigest(), "status": "passed",
                "actual_python_version": PY39["python_version"], "actual_executable": PY39["executable"],
                "candidate_module_paths": {module: "/workspace/src/" + module for module in MODULES[repo]},
                "public_test_counts": {"executed": 1, "passed": 1, "failures": 0, "errors": 0, "skipped": 0},
                "native_input_sha256": digest(task.encode()), "native_input_match_count": 1,
                "owned_run_receipt": {"path": smoke_path, "sha256": smoke_sha}}
        matrix_path = "evidence/" + repo + "/public-task-smokes.json"
        matrix_sha = write(tmp_path / matrix_path, {"schema": OBSERVATION_SCHEMA, "repo_id": repo,
            "image_content_id": image_id, "task_interpreters": interpreters, "observations": observed,
            "all_passed": True, "provider_called": False, "private_assets_used": False})
        qualifications, count_rows, stream_rows = {}, [], []
        for task in tasks:
            qualifications[task] = {}
            for kind in ("baseline", "reference"):
                folder = "evidence/" + repo + "/qualification/" + task + "/" + kind
                request_sha = write(tmp_path / folder / "request.json", {"evaluation_timeout_seconds": 180})
                result = {"status": "completed", "provider_called": False, "owned_cleanup_proven": True,
                    "guard_assets_verified": True, "infrastructure_failure_reason": None, "exception_type": None,
                    "request_sha256": request_sha, "partition_statuses": {"target": "fail" if kind == "baseline" else "pass", "regression": "pass"},
                    "owned_evaluator_cleanup": [{"created": True, "removed": True, "network_none": True} for _ in range(2)]}
                result_path = folder + "/result.json"
                qualifications[task][kind] = {"path": result_path, "sha256": write(tmp_path / result_path, result)}
                for partition in ("target", "regression"):
                    ordinal = len(count_rows) + 1
                    failed = kind == "baseline" and partition == "target"
                    count_rows.append({"ordinal": ordinal, "task_id": task, "kind": kind, "partition": partition,
                        "junit_present": True, "junit_sha256": digest((task + kind + partition).encode()),
                        "testcase_count": 1, "executed": 1, "passed": 0 if failed else 1,
                        "failures": 1 if failed else 0, "errors": 0, "skipped": 0})
                    stream_rows.append({"ordinal": ordinal, "invocation_ordinal": ordinal, "docker_logs_exit_code": 0,
                        "process_exit_code": 1 if failed else 0,
                        "stdout": {"sha256": digest(b""), "bytes": 0}, "stderr": {"sha256": digest(b""), "bytes": 0}})
        numeric_path = "evidence/" + repo + "/qualification-counts.json"
        numeric_sha = write(tmp_path / numeric_path, {"schema": "rsi-memory-v1.opaque-grader-streams/v1",
            "qualification_admission_policy": qualification_admission_policy(),
            "provider_called": False, "raw_content_displayed": False, "junit_counts": count_rows, "streams": stream_rows})
        environment_sha = write(tmp_path / environment_path, {"scenario_id": scenario,
            "tasks": {task: {"upstream_revision": hashlib.sha1(task.encode()).hexdigest()} for task in tasks},
            "solver_lock": {"path": lock_path, "sha256": lock_sha}, "parent_catalog_sha256": catalog_sha,
            **({"pytest_cache_execution": pytest_cache_execution()}
               if repo == "pytest" else {}),
            "task_interpreters": interpreters, "task_interpreter_observations": {"path": matrix_path, "sha256": matrix_sha},
            "qualifications": qualifications, "qualification_observations": {"path": numeric_path, "sha256": numeric_sha}})
        spec = inventory.RepoSpec(repo, scenario, tasks, digest(raw), lock_path, lock_sha,
            image_id, "task-environment", ("synthetic-parent",), "Use the local synthetic public environment.",
            environment_path, environment_sha)
        rows.append(asdict(spec))
    path = tmp_path / "extension.json"
    document = {"schema": extension.SCHEMA, "repositories": rows}
    sha = write(path, document)
    return path, sha, document


def test_original_scope_does_not_silently_expand(scope):
    assert inventory.REPO_IDS == ("sympy", "sphinx", "pandas", "xarray")
    before = [item.metadata() for item in inventory.REPO_SPECS]
    for name in (*extension.NEW_REPO_IDS, "django"):
        with pytest.raises(ValueError):
            inventory.repo_spec(name)
    assert extension.active_extension() is None
    assert [item.metadata() for item in inventory.REPO_SPECS] == before


def test_explicit_pin_admits_fifty_tasks_and_preserves_original_specs(scope, monkeypatch):
    path, sha, _ = scope
    old = tuple(item.metadata() for item in inventory.REPO_SPECS)
    specs = extension.load_extension(path, sha)
    monkeypatch.setattr(codex, "require_binding", lambda binding, spec: binding)
    binding = type("SyntheticBinding", (), {"metadata": lambda self: {"synthetic": True}})()
    assert len(specs) == 5
    for spec in specs:
        assert inventory.repo_spec(spec.repo_id) == spec
        assert inventory.validate_repo_spec(spec) is spec
        assert inventory.verify_repo_files(spec)["scope_extension"]["manifest"]["sha256"] == sha
        for config in (claude.configuration(spec), codex.configuration(spec, binding)):
            assert len(config["assignments"]) == 20
            assert config["initial_bank"] == [] and config["historical_cards_allowed"] is False
            assert config["scope_extension"]["manifest"] == {"path": "extension.json", "sha256": sha}
            assert config["task_environment"] == {"path": spec.task_environment_manifest_path,
                                                   "sha256": spec.task_environment_manifest_sha256}
            for arm in ("none", "memory"):
                assert [row["task_id"] for row in config["assignments"] if row["arm"] == arm] == list(spec.task_ids)
    assert tuple(item.metadata() for item in inventory.REPO_SPECS) == old
    assert len(claude.assignments(inventory.qualification_spec())) == 3
    assert claude.configuration(inventory.qualification_spec())["scope_extension"]["manifest"]["sha256"] == sha
    with pytest.raises(ValueError):
        inventory.repo_spec("django")


@pytest.mark.parametrize("damage", ["task-count", "repo-order", "bool", "hash", "route", "old-scenario", "unknown-field"])
def test_incomplete_or_forged_scope_is_not_activated(scope, damage):
    path, _, document = scope
    row = document["repositories"][0]
    if damage == "task-count": row["task_ids"] = row["task_ids"][:-1]
    if damage == "repo-order": document["repositories"].reverse()
    if damage == "bool": row["qualification"] = 0
    if damage == "hash": row["solver_lock_sha256"] = digest(b"not-the-real-lock")
    if damage == "route": row["catalog_mode"] = "standard"
    if damage == "old-scenario": row["scenario_id"] = inventory.REPO_SPECS[0].scenario_id
    if damage == "unknown-field": row["private_reference"] = "forbidden"
    sha = write(path, document)
    with pytest.raises(ValueError):
        extension.load_extension(path, sha)
    assert extension.active_extension() is None


def test_pin_rechecked_after_activation_and_cannot_be_rebound(scope):
    path, sha, document = scope
    specs = extension.load_extension(path, sha)
    document["repositories"][0]["guidance"] += " changed"
    new_sha = write(path, document)
    with pytest.raises(ValueError, match="manifest changed"):
        inventory.validate_repo_spec(specs[0])
    with pytest.raises(ValueError, match="already active"):
        extension.load_extension(path, new_sha)


def test_unregistered_equal_bool_or_tampered_spec_rejected(scope):
    specs = extension.load_extension(*scope[:2])
    for forged in (replace(specs[0], qualification=0), replace(specs[0], guidance="tampered")):
        with pytest.raises(ValueError, match="exact finite"):
            inventory.validate_repo_spec(forged)


def test_extension_configuration_and_archive_are_exact(scope, tmp_path):
    specs = extension.load_extension(*scope[:2])
    config = claude.configuration(specs[0])
    output = tmp_path / "run"
    output.mkdir()
    assert extension.verify_archived_extension(output, config) is False
    extension.archive_extension(output, config)
    assert extension.verify_archived_extension(output, config) is True
    with pytest.raises(FileExistsError):
        extension.archive_extension(output, config)
    tampered = {**config, "scope_extension": None}
    assert extension.verify_archived_extension(output, tampered) is False
    (output / "scope-extension-manifest.json").write_text("{}")
    assert extension.verify_archived_extension(output, config) is False


def _copy_overlay_source_lock(root):
    from tools.rsi_memory_study import codex_multirepo_images as images
    archive = os.environ.get("AML_PUBLIC_METADATA_ROOT")
    metadata_root = Path(archive).resolve() if archive is not None else Path(__file__).resolve().parents[2]
    source = metadata_root / images.SOURCE_LOCK["path"]
    if archive is None and not source.is_file():
        pytest.skip("Historical overlay source lock is unavailable. Set AML_PUBLIC_METADATA_ROOT to its archive.")
    raw = source.read_bytes()
    assert digest(raw) == images.SOURCE_LOCK["sha256"]
    destination = root / images.SOURCE_LOCK["path"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)


def test_new_five_overlay_context_requires_exact_local_client_binding(scope, tmp_path):
    from tools.rsi_memory_study import codex_multirepo_images as images
    specs = extension.load_extension(*scope[:2])
    _copy_overlay_source_lock(tmp_path)
    historical = images.DOCKERFILE
    assert digest(historical.encode()) == "0d81d8dc0d7fff843aafd3b583818b13060a8cdb86ae9166e4df1b88eeed1df1"
    for spec in specs:
        plan = images.overlay_build_plan(spec.repo_id, data_root=tmp_path)
        body = plan["context_files"]["Dockerfile"]
        assert plan["source_client_image_content_id"] == images.SOURCE_IMAGE_ID
        assert plan["source_client_image_build_arg"] == "CODEX_CLIENT_IMAGE"
        assert body.startswith("ARG SOLVER_PARENT_IMAGE\nARG CODEX_CLIENT_IMAGE\n")
        assert "FROM ${CODEX_CLIENT_IMAGE} AS codex_client\n" in body
        assert "@" + images.SOURCE_IMAGE_ID not in body
        assert body.replace("ARG CODEX_CLIENT_IMAGE\n", "", 1).replace(
            "FROM ${CODEX_CLIENT_IMAGE} AS codex_client\n",
            "FROM agent-memory-lab-codex01591-probe-solver@" + images.SOURCE_IMAGE_ID + " AS codex_client\n", 1) == historical
        assert plan["context_file_sha256s"] == {"Dockerfile": digest(body.encode())}
        assert plan["build_network"] == "none" and plan["pull"] is False
        assert plan["candidate_source_in_context"] is plan["native_model_qualification_inherited"] is False


def test_new_five_completed_build_rejects_historical_registry_digest_context(scope, tmp_path):
    from tools.rsi_memory_study import codex_multirepo_images as images
    spec = extension.load_extension(*scope[:2])[0]
    _copy_overlay_source_lock(tmp_path)
    folder = tmp_path / "build-proof"
    image_id = "sha256:" + "a" * 64
    parent = {"image_content_id": spec.image_content_id, "platform": "linux/arm64", "user": "10001:10001",
        "working_dir": "/workspace", "entrypoint": ["/public-wrapper"], "cmd": ["/bin/sh"],
        "env": ["PUBLIC_ROUTING=unchanged"], "rootfs_layers": ["sha256:" + "1" * 64]}
    overlay = {**parent, "image_content_id": image_id, "rootfs_layers": parent["rootfs_layers"] + ["sha256:" + "2" * 64]}
    def pin(name, value):
        path = folder / name
        return {"path": str(path.relative_to(tmp_path)), "sha256": write(path, value)}
    build = {"schema": images.BUILD_SCHEMA, "status": "BUILT_PROVIDER_FREE", "repo_id": spec.repo_id,
        "image_content_id": image_id, "parent_solver_lock": images._parent_ref(spec),
        "source_client_lock": images.SOURCE_LOCK,
        "context_file_sha256s": images.overlay_build_plan(spec.repo_id, data_root=tmp_path)["context_file_sha256s"],
        "parent_inspection": pin("parent.json", parent), "overlay_inspection": pin("overlay.json", overlay),
        "provider_called": False, "native_model_qualification_inherited": False}
    assert images._verified_build(spec.repo_id, image_id, pin("build.json", build), tmp_path) == spec
    build["context_file_sha256s"] = {"Dockerfile": digest(images.DOCKERFILE.encode())}
    with pytest.raises(ValueError, match="finite binary-only overlay"):
        images._verified_build(spec.repo_id, image_id, pin("build.json", build), tmp_path)


def test_xarray_parent_and_child_config_include_environment_before_sealing():
    spec = inventory.repo_spec("xarray")
    config = claude.configuration(spec)
    assert config["task_environment"] == {"path": spec.task_environment_manifest_path,
                                           "sha256": spec.task_environment_manifest_sha256}
    assert "scope_extension" not in config


def test_new_entrypoint_preview_never_creates_study_or_output(scope, monkeypatch, tmp_path, capsys):
    from tools.rsi_memory_study import run_five_repo as entry
    from agent_memory_lab.experiment_orchestrator import memory_probe_study_run as study
    monkeypatch.setattr(study, "Study", lambda *a, **k: pytest.fail("preview must not create Study"))
    path, sha, _ = scope
    output = tmp_path / "never-created"
    monkeypatch.setattr("sys.argv", ["run_five_repo", "claude", "pytest", str(output),
        "--extension-manifest", str(path), "--extension-manifest-sha256", sha])
    entry.main()
    value = json.loads(capsys.readouterr().out)
    assert value["status"] == "PREVIEW_METADATA_ONLY_NO_PROVIDER_CALLS"
    assert value["configuration"]["initial_bank"] == []
    assert not output.exists()


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_preview_preparation_cannot_load_runtime_admit_images_or_write(scope, monkeypatch, tmp_path, provider):
    import builtins
    import io
    from test_rsi_multirepo_codex_runner import binding as synthetic_binding
    from tools.rsi_memory_study import run_five_repo as entry, task_environment, run_multirepo, run_multirepo_codex
    from agent_memory_lab.experiment_orchestrator import memory_probe_study_run, learning_production_application
    from agent_memory_lab.execution import container_image_admission
    checkout_root = Path(__file__).resolve().parents[2]
    path, sha, _ = scope
    originals = (builtins.open, io.open, os.open)
    def denied(*args, **kwargs):
        raise AssertionError("preview cannot load runtime, admit images, start a Study, or write")
    def readonly_open(delegate):
        def wrapped(file, mode="r", *args, **kwargs):
            assert type(mode) is str and not any(flag in mode for flag in "wax+")
            return delegate(file, mode, *args, **kwargs)
        return wrapped
    def readonly_descriptor(path, flags, *args, **kwargs):
        assert not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        return originals[2](path, flags, *args, **kwargs)
    monkeypatch.setattr(builtins, "open", readonly_open(originals[0]))
    monkeypatch.setattr(io, "open", readonly_open(originals[1]))
    monkeypatch.setattr(os, "open", readonly_descriptor)
    for name in ("mkdir", "makedirs", "remove", "unlink", "rmdir", "rename", "replace", "symlink", "link", "chmod", "system", "fork", "posix_spawn"):
        if hasattr(os, name): monkeypatch.setattr(os, name, denied)
    monkeypatch.setattr(task_environment, "_catalog", denied)
    monkeypatch.setattr(task_environment, "load_frozen_learning_runtime", denied)
    monkeypatch.setattr(task_environment, "admit_probe_solver_image", denied)
    monkeypatch.setattr(learning_production_application, "load_frozen_learning_runtime", denied)
    monkeypatch.setattr(container_image_admission, "inspect_and_admit_container_image", denied)
    monkeypatch.setattr(memory_probe_study_run, "Study", denied)
    monkeypatch.setattr(run_multirepo, "make_study", denied)
    monkeypatch.setattr(run_multirepo_codex, "make_study", denied)
    kwargs = {}
    repo = "pytest"
    if provider == "codex":
        repo = "qualification"
        from tools.rsi_memory_study import codex_multirepo_images
        archive = os.environ.get("AML_PUBLIC_METADATA_ROOT")
        root = Path(archive).resolve() if archive is not None else checkout_root
        lock = root / "artifacts/rsi-memory-v1/environments/codex-multirepo-cli01591-v1-001/sympy/build-002/solver-image.lock.json"
        if archive is None and not lock.is_file():
            proven_binding = synthetic_binding(inventory.qualification_spec())
            lock = root / proven_binding.solver_lock_path

            def read_fixture_binding(lock_path, *, data_root):
                assert data_root == root
                assert Path(data_root, lock_path) == lock
                return proven_binding

            monkeypatch.setattr(codex_multirepo_images, "read_image_binding", read_fixture_binding)
        monkeypatch.setattr(entry, "ROOT", root)
        monkeypatch.setattr(codex_multirepo_images, "ROOT", root)
        kwargs["image_binding_lock"] = lock
    runner, spec, binding, config = entry.prepare(provider, repo, path, sha, **kwargs)
    assert config["scope_extension"]["manifest"]["sha256"] == sha
    assert spec.qualification is (provider == "codex")
    assert (binding is None) is (provider == "claude")
    assert config["initial_bank"] == []
