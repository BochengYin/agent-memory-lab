"""Fake metadata/inspection contracts only; never builds or inspects Docker."""
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from tools.rsi_memory_study import codex_multirepo_images as images
from tools.rsi_memory_study import multirepo_inventory as inventory
from tools.rsi_memory_study.multirepo_inventory import repo_spec, qualification_spec


def test_imports_use_this_source_tree_not_a_live_workspace_fallback():
    source_tree = Path(__file__).resolve().parents[2]
    assert Path(images.__file__).resolve().is_relative_to(source_tree)
    assert Path(inventory.__file__).resolve().is_relative_to(source_tree)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")
    return {"path": str(path.relative_to(path_root(path))), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def path_root(path):
    # The fixture marks its own temporary metadata root, never an image context.
    return next(parent for parent in path.parents if (parent / "fixture-root").is_file())


@pytest.fixture
def metadata_root(tmp_path, monkeypatch):
    (tmp_path / "fixture-root").touch()
    archive = os.environ.get("AML_PUBLIC_METADATA_ROOT")
    source = Path(archive) if archive is not None else Path(__file__).resolve().parents[2]
    refs = [images.SOURCE_LOCK, images.SOURCE_CLIENT_INVENTORY]
    refs += [{"path": repo_spec(repo).solver_lock_path, "sha256": repo_spec(repo).solver_lock_sha256}
             for repo in ("sympy", "sphinx", "pandas", "xarray")]
    if archive is None and any(not (source / ref["path"]).is_file() for ref in refs):
        pytest.skip("Historical image metadata is unavailable. Set AML_PUBLIC_METADATA_ROOT to its archive.")
    for ref in refs:
        raw = (source / ref["path"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == ref["sha256"]
        destination = tmp_path / ref["path"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
    monkeypatch.setattr(images, "ROOT", tmp_path)
    return tmp_path


def image_fixture(root, repo):
    spec = repo_spec(repo)
    folder = root / "fake-proofs" / repo
    image_id = images.SOURCE_IMAGE_ID if repo == "sympy" else "sha256:" + {"sphinx": "a", "pandas": "b", "xarray": "c"}[repo] * 64
    parent = {"image_content_id": spec.image_content_id, "platform": "linux/arm64", "user": "10001:10001",
        "working_dir": "/workspace", "entrypoint": ["/owned-python-routing"] if repo == "xarray" else None,
        "cmd": ["/bin/sh"], "env": ["PINNED_PYTHON_ROUTE=unchanged"], "rootfs_layers": ["sha256:" + "1" * 64]}
    overlay = {**parent, "image_content_id": image_id, "rootfs_layers": parent["rootfs_layers"] + ["sha256:" + "2" * 64]}
    build = {"schema": images.BUILD_SCHEMA, "status": "BUILT_PROVIDER_FREE", "repo_id": repo,
        "image_content_id": image_id, "parent_solver_lock": images._parent_ref(spec),
        "source_client_lock": images.SOURCE_LOCK,
        "context_file_sha256s": images.overlay_build_plan(repo, data_root=root)["context_file_sha256s"],
        "parent_inspection": write(folder / "parent.json", parent),
        "overlay_inspection": write(folder / "overlay.json", overlay),
        "provider_called": False, "native_model_qualification_inherited": False}
    build_ref = write(folder / "build.json", build)
    admission = {"status": "PASS", "image_content_id": image_id, "platform": "linux/arm64",
        "cli_versions": [list(v) for v in images.CLI_VERSIONS], "provider_called": False}
    known = json.loads((root / images.SOURCE_CLIENT_INVENTORY["path"]).read_text())
    qual = {"schema": images.QUALIFICATION_SCHEMA, "status": "PASS_PROVIDER_FREE", "repo_id": repo,
        "image_content_id": image_id, "build_manifest": build_ref,
        "image_admission": write(folder / "admission.json", admission),
        "client_inventory": write(folder / "client.json", known), "public_smokes": [],
        "provider_called": False, "native_model_qualification_inherited": False}
    exclusion = {"schema": images.SOURCE_EXCLUSION_SCHEMA, "repo_id": repo,
        "scope": "target_package_and_known_repository_roots_only; other_repo_dependency_packages_allowed",
        "workspace_empty": True, "known_repository_roots_absent": True,
        "project_python_source_absent": True, "project_distribution_absent": True,
        "unexpected_source_entry_count": 0, "native_shared_object_count": 44 if repo == "pandas" else 0,
        "pinned_pandas_version_bridge_count": 1 if repo == "pandas" else 0}
    probe = {"image": image_id, "network": "none", "read_only": True, "candidate_mounted": False,
        "cleanup_proven": True, "exit_code": 0,
        "script_sha256": hashlib.sha256(images.client_inventory_script(repo, data_root=root).encode()).hexdigest(),
        "result": {"ok": True, "client_inventory": known, "source_exclusion": exclusion}}
    qual.update(images.image_source_exclusion_fields(write(folder / "no-source-probe.json", probe)))
    for i, task in enumerate(spec.task_ids):
        evidence = {"image": image_id, "network": "none", "read_only": True, "candidate_mounted": True,
            "cleanup_proven": True, "exit_code": 0, "result": {"ok": True}}
        qual["public_smokes"].append({"task_id": task, "evidence": write(folder / ("smoke-" + str(i) + ".json"), evidence)})
    qual_ref = write(folder / "qualification.json", qual)
    lock = images.qualified_lock_payload(repo, image_content_id=image_id, build_manifest=build_ref,
        qualification_manifest=qual_ref, data_root=root)
    lock_path = folder / "solver-image.lock.json"
    write(lock_path, lock)
    return lock_path, lock, build, qual


def sync(root, path, lock, build, qual):
    folder = path.parent
    lock["build_manifest"] = write(folder / "build.json", build)
    qual["build_manifest"] = lock["build_manifest"]
    lock["qualification_manifest"] = write(folder / "qualification.json", qual)
    write(path, lock)


@pytest.mark.parametrize("repo", ["sympy", "sphinx", "pandas", "xarray"])
def test_each_finite_repo_binds_only_its_proven_solver_overlay(metadata_root, repo):
    path, lock, _build, _qual = image_fixture(metadata_root, repo)
    binding = images.read_image_binding(path, data_root=metadata_root)
    assert images.validate_image_binding(binding, repo_spec=repo_spec(repo)) is binding
    assert binding.parent_solver_image_content_id == repo_spec(repo).image_content_id
    assert binding.metadata()["native_model_qualification_inherited"] is False
    assert binding.metadata()["image_reference"] == lock["image_reference"]
    assert binding.solver_lock_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_qualification_uses_real_sympy_binding_without_relabelling_spec(metadata_root):
    path, *_ = image_fixture(metadata_root, "sympy")
    binding = images.read_image_binding(path, data_root=metadata_root)
    assert images.validate_image_binding(binding, repo_spec=qualification_spec()).repo_id == "sympy"
    with pytest.raises(ValueError):
        images.validate_image_binding(binding, repo_spec=repo_spec("pandas"))


def test_binary_only_build_plan_cannot_add_project_sources_or_replace_parent_routing(metadata_root):
    for repo in ("sphinx", "pandas", "xarray"):
        plan = images.overlay_build_plan(repo, data_root=metadata_root)
        assert plan["future_image_content_id"] is None and plan["build_network"] == "none" and plan["pull"] is False
        assert set(plan["context_files"]) == {"Dockerfile"}
        dockerfile = plan["context_files"]["Dockerfile"]
        assert "COPY --from=codex_client /opt/aml-native-client/ /opt/aml-native-client/" in dockerfile
        assert "COPY ." not in dockerfile and "COPY /workspace" not in dockerfile
        assert "ENTRYPOINT" not in dockerfile and "ENV " not in dockerfile
    assert images.overlay_build_plan("sympy", data_root=metadata_root)["reuse_existing_image_content_id"] == images.SOURCE_IMAGE_ID
    assert images.overlay_build_plan("sympy", data_root=metadata_root)["context_files"] == {}


@pytest.mark.parametrize("damage", ["pending_image", "pending_qualification", "foreign_parent", "unqualified_bypass", "native_claim", "bool_claim",
    "routing", "layers", "context", "client_bytes", "old_cli", "task_missing", "task_reordered", "cleanup", "network", "source_changed"])
def test_incomplete_or_modified_materials_never_activate(metadata_root, damage):
    path, lock, build, qual = image_fixture(metadata_root, "xarray")
    if damage == "pending_image": lock["image_content_id"] = None
    elif damage == "pending_qualification": qual["status"] = "PENDING"
    elif damage == "foreign_parent": lock["parent_solver_lock"] = images._parent_ref(repo_spec("pandas"))
    elif damage == "native_claim": qual["native_model_qualification_inherited"] = True
    elif damage == "bool_claim": qual["provider_called"] = 0
    elif damage == "routing":
        p = metadata_root / build["overlay_inspection"]["path"]; value = json.loads(p.read_text()); value["entrypoint"] = None
        build["overlay_inspection"] = write(p, value)
    elif damage == "layers":
        p = metadata_root / build["overlay_inspection"]["path"]; value = json.loads(p.read_text()); value["rootfs_layers"] = ["sha256:" + "9" * 64]
        build["overlay_inspection"] = write(p, value)
    elif damage == "context": build["context_file_sha256s"]["answer.py"] = "a" * 64
    elif damage == "client_bytes":
        p = metadata_root / qual["client_inventory"]["path"]; value = json.loads(p.read_text()); value["entries"].append({"path": "candidate.py"})
        qual["client_inventory"] = write(p, value)
    elif damage == "old_cli":
        p = metadata_root / qual["image_admission"]["path"]; value = json.loads(p.read_text()); value["cli_versions"][1][2] = "codex-cli 0.144.1"
        qual["image_admission"] = write(p, value)
    elif damage == "task_missing": qual["public_smokes"].pop()
    elif damage == "task_reordered": qual["public_smokes"].reverse()
    elif damage in ("cleanup", "network"):
        p = metadata_root / qual["public_smokes"][0]["evidence"]["path"]; value = json.loads(p.read_text())
        value["cleanup_proven" if damage == "cleanup" else "network"] = False if damage == "cleanup" else "bridge"
        qual["public_smokes"][0]["evidence"] = write(p, value)
    elif damage == "source_changed": (metadata_root / images.SOURCE_LOCK["path"]).write_text("{}")
    if damage == "unqualified_bypass":
        binding = images.read_image_binding(path, data_root=metadata_root)
        qual["status"] = "PENDING"; sync(metadata_root, path, lock, build, qual)
        with pytest.raises(ValueError): images.validate_image_binding(binding, repo_spec=repo_spec("xarray"), require_qualified=False)
    else:
        sync(metadata_root, path, lock, build, qual)
        with pytest.raises(ValueError): images.read_image_binding(path, data_root=metadata_root)


def test_raw_sha_duplicate_and_symlink_tampering_fail_closed(metadata_root):
    path, lock, build, qual = image_fixture(metadata_root, "pandas")
    (metadata_root / qual["image_admission"]["path"]).write_text("{}")
    with pytest.raises(ValueError): images.read_image_binding(path, data_root=metadata_root)
    raw = path.read_text(); path.write_text(raw[:-2] + ',"platform":"linux/arm64"}\n')
    with pytest.raises(ValueError): images.read_image_binding(path, data_root=metadata_root)
    alias = path.parent / "alias.json"; alias.symlink_to(path)
    with pytest.raises(ValueError): images.read_image_binding(alias, data_root=metadata_root)


@dataclass(frozen=True)
class Cli:
    cli_id: str
    executable_path: PurePosixPath
    version: str


@dataclass(frozen=True)
class ParentRequest:
    image_reference: str
    expected_platform: str = "linux/arm64"
    expected_cli_versions: tuple = (Cli("claude", PurePosixPath("/usr/local/bin/claude"), "2.1.185 (Claude Code)"),
        Cli("codex", PurePosixPath("/usr/local/bin/codex"), "codex-cli 0.144.1"))
    expected_tools: tuple = ("original_tool_SHA",)
    expected_dependency_versions: tuple = ("original_public_dependencies",)
    expected_python_version: str = "original_python"
    expected_node_version: str = "original_node"


@pytest.mark.parametrize("repo", ["sympy", "sphinx", "pandas", "xarray"])
def test_admission_keeps_every_parent_expectation_except_exact_image_and_cli(metadata_root, monkeypatch, repo):
    path, lock, *_ = image_fixture(metadata_root, repo)
    parent = ParentRequest("agent-memory-lab-memory-probe-solver@" + repo_spec(repo).image_content_id)
    calls = []
    def original(p):
        calls.append(p)
        return parent
    monkeypatch.setattr(images, "_parent_admission_request", original)
    observed = images.codex_sequence_image_admission_request(path, data_root=metadata_root)
    assert observed == replace(parent, image_reference=lock["image_reference"], expected_cli_versions=tuple(
        replace(v, version=images.CLI_VERSION) if v.cli_id == "codex" else v for v in parent.expected_cli_versions))
    assert calls == [metadata_root / repo_spec(repo).solver_lock_path]


def test_forged_dto_and_untrusted_image_cannot_claim_admission(metadata_root):
    path, *_ = image_fixture(metadata_root, "sympy")
    binding = images.read_image_binding(path, data_root=metadata_root)
    with pytest.raises(ValueError): images.validate_image_binding(replace(binding, image_content_id="sha256:" + "0" * 64), repo_spec=repo_spec("sympy"))
    with pytest.raises(ValueError): images.require_admitted_codex_image(SimpleNamespace(
        image_content_id=binding.image_content_id, image_reference=images.IMAGE_PREFIX + binding.image_content_id,
        platform="linux/arm64"), binding=binding, repo_spec=repo_spec("sympy"))


def test_direct_wrapper_cannot_rebase_qualified_proof_to_a_foreign_data_root(metadata_root, monkeypatch):
    path, *_ = image_fixture(metadata_root, "sympy")
    binding = images.read_image_binding(path, data_root=metadata_root)
    monkeypatch.setattr(images, "ROOT", metadata_root.parent)
    with pytest.raises(ValueError):
        images.validate_image_binding(binding, repo_spec=repo_spec("sympy"))


@pytest.mark.parametrize("repo", ["sympy", "sphinx", "pandas", "xarray"])
def test_prospective_inspection_has_no_qualification_cycle_and_does_not_create_a_binding(metadata_root, monkeypatch, repo):
    path, lock, _build, _qual = image_fixture(metadata_root, repo)
    (metadata_root / lock["qualification_manifest"]["path"]).unlink()
    path.unlink()
    parent = ParentRequest("agent-memory-lab-memory-probe-solver@" + repo_spec(repo).image_content_id)
    monkeypatch.setattr(images, "_parent_admission_request", lambda _: parent)
    request = images.prospective_image_admission_request(repo, image_content_id=lock["image_content_id"],
        build_manifest=lock["build_manifest"], data_root=metadata_root)
    assert request.image_reference == lock["image_reference"]
    assert request.expected_tools == parent.expected_tools and request.expected_dependency_versions == parent.expected_dependency_versions
    assert not isinstance(request, images.CodexImageBinding)
    # The ordinary runtime request still cannot activate without complete qual.
    write(path, lock)
    with pytest.raises(ValueError): images.read_image_binding(path, data_root=metadata_root)
    with pytest.raises(ValueError): images.codex_sequence_image_admission_request(path, data_root=metadata_root)


@pytest.mark.parametrize("damage", ["pending", "wrong_image", "routing", "context"])
def test_prospective_request_still_requires_exact_completed_build_materials(metadata_root, monkeypatch, damage):
    path, lock, build, _qual = image_fixture(metadata_root, "xarray")
    image_id = lock["image_content_id"]
    if damage == "pending": build["status"] = "PENDING"
    elif damage == "wrong_image": image_id = None
    elif damage == "routing":
        p = metadata_root / build["overlay_inspection"]["path"]
        value = json.loads(p.read_text()); value["env"] = []
        build["overlay_inspection"] = write(p, value)
    else: build["context_file_sha256s"]["Dockerfile"] = "0" * 64
    build_ref = write(path.parent / "build.json", build)
    monkeypatch.setattr(images, "_parent_admission_request", lambda _: pytest.fail("invalid material reached image request"))
    with pytest.raises(ValueError): images.prospective_image_admission_request("xarray", image_content_id=image_id,
        build_manifest=build_ref, data_root=metadata_root)


@pytest.mark.parametrize("damage", ["candidate", "script", "source", "repo", "unclosed", "client_join", "missing"])
def test_qualified_binding_requires_actual_no_candidate_source_exclusion(metadata_root, damage):
    path, lock, build, qual = image_fixture(metadata_root, "pandas")
    p = metadata_root / qual["source_exclusion"]["path"]
    value = json.loads(p.read_text())
    if damage == "candidate": value["candidate_mounted"] = True
    elif damage == "script": value["script_sha256"] = "0" * 64
    elif damage == "source": value["result"]["source_exclusion"]["project_python_source_absent"] = False
    elif damage == "repo": value["result"]["source_exclusion"]["repo_id"] = "xarray"
    elif damage == "unclosed": value["cleanup_proven"] = False
    elif damage == "client_join": value["result"]["client_inventory"] = {}
    else: qual.pop("source_exclusion")
    if damage != "missing": qual["source_exclusion"] = write(p, value)
    sync(metadata_root, path, lock, build, qual)
    with pytest.raises(ValueError): images.read_image_binding(path, data_root=metadata_root)


def probe_filesystem(tmp_path, repo):
    client = tmp_path / "client"
    launcher = client / "node_modules/@openai/codex/bin/codex.js"
    launcher.parent.mkdir(parents=True); launcher.write_text("PUBLIC_FAKE_LAUNCHER")
    link = client / "node_modules/.bin/codex"; link.parent.mkdir(parents=True)
    link.symlink_to("../@openai/codex/bin/codex.js")
    global_cli = tmp_path / "global-codex"; global_cli.symlink_to(link)
    admission = tmp_path / "image-admission.json"; admission.write_text("{}")
    workspace = tmp_path / "workspace"; workspace.mkdir()
    site = tmp_path / "site"; site.mkdir()
    return {"client_root": str(client), "global_codex": str(global_cli), "admission": str(admission),
        "workspace": str(workspace), "search_roots": [str(site)], "include_sys_path": False,
        "repository_roots": [str(tmp_path / "forbidden-repository")]}


def run_inventory(repo, settings, capsys):
    program = images._client_inventory_program(repo, paths=settings)
    exec(compile(program, "<public-client-source-probe>", "exec"), {})
    output = capsys.readouterr()
    assert not output.err
    return json.loads(output.out)


def test_inventory_program_hashes_client_and_does_not_ban_other_repo_dependencies(tmp_path, capsys):
    settings = probe_filesystem(tmp_path, "xarray")
    # Full path ordering must match the historical public manifest. Path's
    # component ordering differs for a package and its hyphenated sibling.
    sibling = Path(settings["client_root"]) / "node_modules/@openai/codex-linux-arm64"
    sibling.mkdir(); (sibling / "native.bin").write_bytes(b"PUBLIC_FAKE_NATIVE")
    dependency = Path(settings["search_roots"][0]) / "pandas/__init__.py"
    dependency.parent.mkdir(); dependency.write_text("PUBLIC_LEGITIMATE_DEPENDENCY")
    result = run_inventory("xarray", settings, capsys)
    assert result["ok"] is True
    inventory = result["client_inventory"]
    assert set(inventory) == {"entries", "global_codex", "admission_sha256", "admission_bytes"}
    assert [row["path"] for row in inventory["entries"]] == sorted(row["path"] for row in inventory["entries"])
    item = next(row for row in inventory["entries"] if row["path"].endswith("codex.js"))
    assert item["sha256"] == hashlib.sha256(b"PUBLIC_FAKE_LAUNCHER").hexdigest()
    link = next(row for row in inventory["entries"] if row["path"] == "client/node_modules/.bin/codex")
    assert link["target_sha256"] == hashlib.sha256(link["target"].encode()).hexdigest()
    target = Path(settings["search_roots"][0]) / "xarray/__init__.py"
    target.parent.mkdir(); target.write_text("SECRET_TARGET_SOURCE_BODY")
    result = run_inventory("xarray", settings, capsys)
    assert result["ok"] is False
    assert result["source_exclusion"]["unexpected_source_entry_count"] == 1
    assert "SECRET_TARGET_SOURCE_BODY" not in json.dumps(result)


@pytest.mark.parametrize("damage", [None, "source", "bridge", "native_count"])
def test_pandas_source_exclusion_allows_only_exact_native_runtime(tmp_path, capsys, damage):
    settings = probe_filesystem(tmp_path, "pandas")
    package = Path(settings["search_roots"][0]) / "pandas"; package.mkdir()
    for index in range(44): (package / ("native" + str(index) + ".so")).write_bytes(b"PUBLIC_FAKE_NATIVE")
    (package / "_version_meson.py").write_bytes(b"PUBLIC_FAKE_VERSION_BRIDGE")
    settings["pandas_version_bridge_sha256"] = hashlib.sha256(b"PUBLIC_FAKE_VERSION_BRIDGE").hexdigest()
    if damage == "source": (package / "core.py").write_text("SECRET_IMPLEMENTATION")
    elif damage == "bridge": (package / "_version_meson.py").write_text("SECRET_ALTERED_BRIDGE")
    elif damage == "native_count": (package / "native43.so").unlink()
    result = run_inventory("pandas", settings, capsys)
    assert result["ok"] is (damage is None)
    assert "SECRET_" not in json.dumps(result)


@pytest.mark.parametrize("damage", ["workspace", "repository", "distribution"])
def test_no_candidate_probe_rejects_known_source_roots_and_distribution(tmp_path, capsys, damage):
    settings = probe_filesystem(tmp_path, "sympy")
    if damage == "workspace": (Path(settings["workspace"]) / "candidate.py").write_text("SECRET_CANDIDATE")
    elif damage == "repository": Path(settings["repository_roots"][0]).mkdir()
    else: (Path(settings["search_roots"][0]) / "sympy-1.0.dist-info").mkdir()
    result = run_inventory("sympy", settings, capsys)
    assert result["ok"] is False and "SECRET_CANDIDATE" not in json.dumps(result)


def test_pandas_native_fallback_is_scanned_even_when_not_on_python_path(metadata_root, tmp_path, capsys):
    assert "/opt/probe-pandas-native" in images.client_inventory_script("pandas", data_root=metadata_root)
    settings = probe_filesystem(tmp_path / "isolated", "pandas")
    fallback = tmp_path / "native-fallback"; package = fallback / "pandas"; package.mkdir(parents=True)
    settings["search_roots"].append(str(fallback))
    for index in range(44): (package / ("native" + str(index) + ".so")).write_bytes(b"PUBLIC_FAKE_NATIVE")
    (package / "_version_meson.py").write_bytes(b"PUBLIC_FAKE_VERSION_BRIDGE")
    settings["pandas_version_bridge_sha256"] = hashlib.sha256(b"PUBLIC_FAKE_VERSION_BRIDGE").hexdigest()
    result = run_inventory("pandas", settings, capsys)
    assert result["ok"] is True
    assert result["source_exclusion"]["native_shared_object_count"] == 44
    (package / "unexpected_implementation.py").write_text("SECRET_FALLBACK_IMPLEMENTATION")
    result = run_inventory("pandas", settings, capsys)
    assert result["ok"] is False
    assert result["source_exclusion"]["unexpected_source_entry_count"] == 1
    assert "SECRET_FALLBACK_IMPLEMENTATION" not in json.dumps(result)
