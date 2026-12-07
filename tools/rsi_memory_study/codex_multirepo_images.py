"""Finite, provider-free Codex01591 solver overlays; no Docker calls are made.

The original RepoSpec remains the public task/evaluator identity. A separate
binding replaces only its solver image. No pending image or historical native
qualification is promoted by this module. Old codex01591_image guards stay as-is.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import re

from tools.rsi_memory_study.multirepo_inventory import ROOT, repo_spec, validate_repo_spec

SCHEMA = "rsi-memory-v1.codex-multirepo-solver-overlay-lock/v1"
BUILD_SCHEMA = "rsi-memory-v1.codex-multirepo-image-build/v1"
QUALIFICATION_SCHEMA = "rsi-memory-v1.codex-multirepo-image-qualification/v1"
SOURCE_EXCLUSION_SCHEMA = "rsi-memory-v1.codex-multirepo-target-source-exclusion/v1"
STATUS = "PROVIDER_FREE_QUALIFIED_NATIVE_UNQUALIFIED"
IMAGE_PREFIX = "agent-memory-lab-codex01591-probe-solver@"
CLI_VERSION = "codex-cli 0.159.1"
SOURCE_IMAGE_ID = "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
SOURCE_LOCK = {
    "path": "artifacts/rsi-memory-v1/codex01591-client-qualification-20261110-001/build-001/solver-image.lock.json",
    "sha256": "9731c0500ffae19fb9b9bfe12f88dd319f236f08b667244c5e507924bc7f6a50",
}
SOURCE_CLIENT_INVENTORY = {
    "path": "artifacts/rsi-memory-v1/codex01591-client-qualification-20261110-001/image-inventory-audit-001/client-inventory.actual.json",
    "sha256": "2d3bcee28366662f42b0f0263c5556418cd3497ea54766346fe49c7adf12283e",
}
# Unchanged public package identities from codex01591_image.METADATA.
PUBLIC_PACKAGE_METADATA = {
    "launcher_tarball_sha256": "ee2532f6abd38c08a7358c6a22fb4d5d58fe29f81812e11fe1842a0564e88016",
    "native_tarball_sha256": "c06c0bed5af67fc8d2815a9f756113855f97a05f7c755b45efea3b12bb060b1a",
    "launcher_response_sha256": "0bd6d6248491689f68d76e2d78e5563641c083bbe39b2d7b2f44020febbbd1e2",
    "native_response_sha256": "09e50375866a0a450f2385c1a9d95f554b2529dd84ad8b2695e492304b6a2c1a",
    "native_optional_alias": "npm:@openai/codex@0.159.1-linux-arm64",
    "launcher_integrity": "sha512-tCAmvOk40hcmVDefwV4Jae/i5eAMrl7qUCRYUq1uYiQGZoIIVSCa/b3Fs+0uXG46p4jaG2DzqhG/RIunvnOa1g==",
    "native_integrity": "sha512-SUuxUCTWkvmzrCPIpRHMlivwSsL2STeUv6Dqm/TkUwYFfaqAQqZ8uIq8+d3SnYJsXiz1bkoiIdy8CSuptfEBfQ==",
}
CLI_VERSIONS = (("claude", "/usr/local/bin/claude", "2.1.185 (Claude Code)"),
                ("codex", "/usr/local/bin/codex", CLI_VERSION))
PANDAS_VERSION_BRIDGE_SHA256 = "5c2b9b6fa2fd421afb810a8ddf087d8ac73d56bcfa7e9ba284031d226af2cc7e"
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_IMAGE = re.compile(r"sha256:[a-f0-9]{64}\Z")
_LOCK_KEYS = {"schema", "status", "repo_id", "image_content_id", "image_reference", "platform",
              "parent_solver_lock", "source_client_lock", "source_client_inventory",
              "public_package_metadata", "build_manifest", "qualification_manifest"}


def _require(value, message):
    if not value:
        raise ValueError(message)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _canonical(value):
    return _sha(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode())


def _root(data_root):
    path = ROOT if data_root is None else Path(data_root)
    _require(path.is_absolute() and path.is_dir() and path.resolve() == path,
             "ordinary absolute data root required")
    return path


def _inside(value, root):
    path = Path(value)
    path = path if path.is_absolute() else root / path
    _require(".." not in path.parts and path.is_relative_to(root)
             and not any(p.is_symlink() for p in (path, *path.parents)), "ordinary contained image evidence required")
    return path


def _read(path, root):
    path = _inside(path, root)
    _require(path.is_file() and path.stat().st_size <= 16777216, "bounded image metadata required")
    before = path.stat()
    raw = path.read_bytes()
    after = path.stat()
    _require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
             == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns), "image evidence changed during read")
    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, "duplicate image metadata key")
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite image metadata")))
    _require(type(value) is dict, "image evidence must be an object")
    return value, raw


def _ref(value, root):
    _require(type(value) is dict and set(value) == {"path", "sha256"}
             and type(value["path"]) is str and type(value["sha256"]) is str
             and _HASH.fullmatch(value["sha256"]), "exact raw image reference required")
    parsed, raw = _read(value["path"], root)
    _require(_sha(raw) == value["sha256"], "image reference SHA differs")
    return parsed


def _spec(repo_id):
    # A qualification consumer uses the same genuine SymPy/base binding; its
    # synthetic RepoSpec and subsequent native qualification remain distinct.
    _require(type(repo_id) is str, "finite image repository ID required")
    return repo_spec(repo_id)


def _parent_ref(spec):
    return {"path": spec.solver_lock_path, "sha256": spec.solver_lock_sha256}


def _checked_parent(spec, root):
    parent = _ref(_parent_ref(spec), root)
    _require(parent.get("image_content_id") == spec.image_content_id and parent.get("platform") == "linux/arm64",
             "finite parent solver identity differs")
    source = _ref(SOURCE_LOCK, root)
    _require(source.get("image_content_id") == SOURCE_IMAGE_ID
             and source.get("public_package_metadata") == PUBLIC_PACKAGE_METADATA,
             "existing public Codex01591 source identity differs")
    return parent


DOCKERFILE = '''ARG SOLVER_PARENT_IMAGE
FROM agent-memory-lab-codex01591-probe-solver@''' + SOURCE_IMAGE_ID + ''' AS codex_client
FROM ${SOLVER_PARENT_IMAGE}
USER 0:0
COPY --from=codex_client /opt/aml-native-client/ /opt/aml-native-client/
RUN ln -sfn /opt/aml-native-client/node_modules/.bin/codex /usr/local/bin/codex \\
    && /usr/bin/python3 -c 'import json; from pathlib import Path; p=Path("/opt/agent-memory-lab/image-admission.json"); d=json.loads(p.read_text()); rows=[r for r in d["cli_versions"] if r["cli_id"]=="codex"]; assert len(rows)==1 and rows[0]["version"]=="codex-cli 0.144.1"; rows[0]["version"]="codex-cli 0.159.1"; p.write_text(json.dumps(d,sort_keys=True,indent=2)+"\\n")'
USER 10001:10001
WORKDIR /workspace
'''

# The local source pin is an image config ID, not a registry manifest digest.
# New-five producers bind it to a temporary local tag before invoking BuildKit.
# Keep the historical four-repository context byte-for-byte unchanged.
NEW_FIVE_DOCKERFILE = DOCKERFILE.replace(
    "ARG SOLVER_PARENT_IMAGE\n", "ARG SOLVER_PARENT_IMAGE\nARG CODEX_CLIENT_IMAGE\n", 1
).replace(
    "FROM agent-memory-lab-codex01591-probe-solver@" + SOURCE_IMAGE_ID + " AS codex_client\n",
    "FROM ${CODEX_CLIENT_IMAGE} AS codex_client\n", 1,
)


def overlay_build_plan(repo_id, *, data_root=None):
    """Return context bytes only; never build, download or copy project sources."""
    root, spec = _root(data_root), _spec(repo_id)
    _checked_parent(spec, root)
    from tools.rsi_memory_study.five_repo_inventory import NEW_REPO_IDS
    new_five = repo_id in NEW_REPO_IDS
    context = {} if repo_id == "sympy" else {"Dockerfile": NEW_FIVE_DOCKERFILE if new_five else DOCKERFILE}
    result = {"schema": BUILD_SCHEMA, "status": "PENDING_FRESH_IMAGE_QUALIFICATION",
        "repo_id": repo_id, "parent_solver_lock": _parent_ref(spec),
        "parent_image_content_id": spec.image_content_id, "source_client_lock": dict(SOURCE_LOCK),
        "reuse_existing_image_content_id": SOURCE_IMAGE_ID if repo_id == "sympy" else None,
        "future_image_content_id": None, "context_files": context,
        "context_file_sha256s": {name: _sha(body.encode()) for name, body in context.items()},
        "build_network": "none", "pull": False, "platform": "linux/arm64",
        "candidate_source_in_context": False, "native_model_qualification_inherited": False}
    if new_five:
        result.update(source_client_image_content_id=SOURCE_IMAGE_ID,
                      source_client_image_build_arg="CODEX_CLIENT_IMAGE")
    return result


_CLIENT_INVENTORY_PROGRAM = r'''
import hashlib, json, os, pathlib, stat, sys
settings = __SETTINGS_LITERAL__
result = {'ok': False}
try:
    root = pathlib.Path(settings['client_root'])
    entries = []
    total_bytes = 0
    paths = [root, *sorted(root.rglob('*'), key=lambda p: p.relative_to(root).as_posix())]
    assert len(paths) <= 4096
    for path in paths:
        info = path.lstat()
        row = {'path': 'client' + ('/' + path.relative_to(root).as_posix() if path != root else ''),
               'mode': format(stat.S_IMODE(info.st_mode), '04o')}
        if path.is_symlink():
            target = os.readlink(path)
            assert path.resolve().is_relative_to(root.resolve())
            row.update(type='symlink', target=target, target_sha256=hashlib.sha256(target.encode()).hexdigest())
        elif path.is_dir():
            row['type'] = 'directory'
        else:
            assert path.is_file()
            digest = hashlib.sha256()
            with path.open('rb') as source:
                for chunk in iter(lambda: source.read(1048576), b''):
                    total_bytes += len(chunk)
                    assert total_bytes <= 1073741824
                    digest.update(chunk)
            row.update(type='file', size=info.st_size, sha256=digest.hexdigest())
        entries.append(row)
    global_cli = pathlib.Path(settings['global_codex'])
    assert global_cli.is_symlink() and global_cli.resolve().is_relative_to(root.resolve())
    admission = pathlib.Path(settings['admission']).read_bytes()
    result['client_inventory'] = {'entries': entries,
        'global_codex': {'type': 'symlink', 'mode': format(stat.S_IMODE(global_cli.lstat().st_mode), '04o'),
                         'target': os.readlink(global_cli), 'resolved': str(global_cli.resolve())},
        'admission_sha256': hashlib.sha256(admission).hexdigest(), 'admission_bytes': len(admission)}
    repo = settings['repo_id']
    search = set(settings['search_roots'])
    if settings['include_sys_path']:
        search.update(str(pathlib.Path(p).resolve()) for p in sys.path if p and pathlib.Path(p).is_dir())
    packages = set()
    distribution_absent = True
    for directory in sorted(search):
        site = pathlib.Path(directory)
        if not site.is_dir():
            continue
        for name in (repo, repo + '.py', repo + '.pyc'):
            candidate = site / name
            if candidate.exists() or candidate.is_symlink():
                packages.add(candidate)
        for entry in site.iterdir():
            normalized = entry.name.lower()
            if (normalized.startswith(repo + '-') or normalized.startswith(repo + '_')) and normalized.endswith(('.dist-info', '.egg-info', '.egg-link')):
                distribution_absent = False
    bad_source, native, bridges = [], set(), set()
    for package in sorted(packages):
        paths = [package, *sorted(package.rglob('*'))] if package.is_dir() and not package.is_symlink() else [package]
        assert len(paths) <= 8192
        for path in paths:
            if path.is_symlink():
                bad_source.append(str(path))
            elif path.is_file():
                relative = path.relative_to(package).as_posix() if path != package else path.name
                if repo == 'pandas' and path.suffix == '.so':
                    native.add(str(path.resolve()))
                elif (repo == 'pandas' and relative == '_version_meson.py'
                      and hashlib.sha256(path.read_bytes()).hexdigest() == settings['pandas_version_bridge_sha256']):
                    bridges.add(str(path.resolve()))
                else:
                    # A package containing any other implementation/test/data
                    # file is outside the finite native-only Pandas allowance.
                    bad_source.append(str(path))
    workspace = pathlib.Path(settings['workspace'])
    workspace_empty = not workspace.exists() or workspace.is_dir() and not any(workspace.iterdir())
    known_roots_absent = all(not pathlib.Path(p).exists() for p in settings['repository_roots'])
    native_allowance = (len(native) == 44 and len(bridges) == 1) if repo == 'pandas' else not packages
    source_absent = not bad_source and native_allowance
    exclusion = {'schema': settings['source_exclusion_schema'], 'repo_id': repo,
        'scope': 'target_package_and_known_repository_roots_only; other_repo_dependency_packages_allowed',
        'workspace_empty': bool(workspace_empty), 'known_repository_roots_absent': known_roots_absent,
        'project_python_source_absent': source_absent, 'project_distribution_absent': distribution_absent,
        'unexpected_source_entry_count': len(bad_source), 'native_shared_object_count': len(native),
        'pinned_pandas_version_bridge_count': len(bridges)}
    result['source_exclusion'] = exclusion
    result['ok'] = bool(workspace_empty and known_roots_absent and source_absent and distribution_absent)
except Exception as error:
    result['exception_type'] = type(error).__name__
print(json.dumps(result, sort_keys=True))
'''


def _client_inventory_program(repo_id, *, paths=None, data_root=None):
    spec = _spec(repo_id)
    settings = {"repo_id": repo_id, "source_exclusion_schema": SOURCE_EXCLUSION_SCHEMA,
        "pandas_version_bridge_sha256": PANDAS_VERSION_BRIDGE_SHA256,
        "client_root": "/opt/aml-native-client", "global_codex": "/usr/local/bin/codex", "include_sys_path": True,
        "admission": "/opt/agent-memory-lab/image-admission.json", "workspace": "/workspace",
        "repository_roots": ["/app/code", "/authoritative", "/reference_solution", "/opt/" + repo_id + "-source"],
        "search_roots": ["/usr/local/lib/python3.11/dist-packages", "/usr/local/lib/python3.11/site-packages",
            "/usr/lib/python3/dist-packages", "/opt/probe-python39/lib/python3.9/site-packages",
            "/opt/xarray-python310/lib/python3.10/site-packages"]}
    if repo_id == "pandas":
        # The pinned native-only parent intentionally keeps this fallback
        # outside sys.path; probe_pandas_native loads only its44.so/bridge.
        settings["search_roots"].append("/opt/probe-pandas-native")
    if paths is not None:
        # Internal filesystem-test seam; the public producer has fixed paths.
        _require(type(paths) is dict and set(paths).issubset(settings) and "repo_id" not in paths,
                 "finite internal probe path overrides required")
        settings.update(paths)
    from tools.rsi_memory_study.five_repo_inventory import NEW_REPO_IDS
    if repo_id in NEW_REPO_IDS:
        from tools.rsi_memory_study.five_repo_image_policy import image_policy, inventory_program
        root = _root(data_root)
        parent = _ref(_parent_ref(spec), root)
        policy = image_policy(repo_id, parent, lambda pin: _ref(pin, root))
        settings["search_roots"] = [*settings["search_roots"], "/opt/probe-python38/lib/python3.8/site-packages"]
        return inventory_program(_CLIENT_INVENTORY_PROGRAM, settings, policy)
    return _CLIENT_INVENTORY_PROGRAM.replace("__SETTINGS_LITERAL__", repr(settings))


def client_inventory_script(repo_id, *, data_root=None):
    """Fixed no-candidate client-byte and per-target source-exclusion probe."""
    root, spec = _root(data_root), _spec(repo_id)
    _checked_parent(spec, root)
    _ref(SOURCE_CLIENT_INVENTORY, root)
    return _client_inventory_program(repo_id, data_root=root)


def image_source_exclusion_fields(probe_ref):
    """Finite qualification-envelope addition; actual proof is read on admit."""
    _require(type(probe_ref) is dict and set(probe_ref) == {"path", "sha256"}
        and type(probe_ref["path"]) is str and type(probe_ref["sha256"]) is str
        and _HASH.fullmatch(probe_ref["sha256"]), "exact source-exclusion reference required")
    return {"source_exclusion": dict(probe_ref)}


def _inspect(value, image_id):
    keys = {"image_content_id", "platform", "user", "working_dir", "entrypoint", "cmd", "env", "rootfs_layers"}
    _require(set(value) == keys and value["image_content_id"] == image_id
             and value["platform"] == "linux/arm64" and value["user"] == "10001:10001"
             and value["working_dir"] == "/workspace"
             and all(value[k] is None or type(value[k]) is list
                     and all(type(x) is str for x in value[k]) for k in ("entrypoint", "cmd"))
             and type(value["env"]) is list and all(type(x) is str for x in value["env"])
             and type(value["rootfs_layers"]) is list
             and value["rootfs_layers"] and all(type(x) is str and _IMAGE.fullmatch(x) for x in value["rootfs_layers"]),
             "sanitized image inspection identity differs")
    return value


def _verified_build(repo_id, image_id, build_manifest, root):
    """Check a completed finite build without requiring its future smokes."""
    spec = _spec(repo_id)
    _checked_parent(spec, root)
    _require(type(image_id) is str and _IMAGE.fullmatch(image_id) and image_id != spec.image_content_id
             and (spec.repo_id != "sympy" or image_id == SOURCE_IMAGE_ID), "overlay immutable identity differs")
    build = _ref(build_manifest, root)
    _require(set(build) == {"schema", "status", "repo_id", "image_content_id", "parent_solver_lock",
        "source_client_lock", "context_file_sha256s", "parent_inspection", "overlay_inspection", "provider_called", "native_model_qualification_inherited"}
        and build["schema"] == BUILD_SCHEMA and build["status"] == "BUILT_PROVIDER_FREE"
        and build["repo_id"] == spec.repo_id and build["image_content_id"] == image_id
        and build["parent_solver_lock"] == _parent_ref(spec) and build["source_client_lock"] == SOURCE_LOCK
        and build["provider_called"] is build["native_model_qualification_inherited"] is False
        and build["context_file_sha256s"] == overlay_build_plan(spec.repo_id, data_root=root)["context_file_sha256s"],
        "build manifest is incomplete or not the finite binary-only overlay")
    parent = _inspect(_ref(build["parent_inspection"], root), spec.image_content_id)
    overlay = _inspect(_ref(build["overlay_inspection"], root), image_id)
    _require(all(parent[k] == overlay[k] for k in ("user", "working_dir", "entrypoint", "cmd", "env"))
             and overlay["rootfs_layers"][:len(parent["rootfs_layers"])] == parent["rootfs_layers"],
             "overlay changed inherited bootstrap/Python routing or parent layers")
    return spec


def _verified_materials(lock, root):
    spec = _spec(lock.get("repo_id"))
    _require(set(lock) == _LOCK_KEYS and lock["schema"] == SCHEMA and lock["status"] == STATUS
             and lock["platform"] == "linux/arm64" and lock["parent_solver_lock"] == _parent_ref(spec)
             and lock["source_client_lock"] == SOURCE_LOCK and lock["source_client_inventory"] == SOURCE_CLIENT_INVENTORY
             and lock["public_package_metadata"] == PUBLIC_PACKAGE_METADATA, "unqualified or foreign overlay lock")
    image_id = lock["image_content_id"]
    _verified_build(spec.repo_id, image_id, lock["build_manifest"], root)
    _require(lock["image_reference"] == IMAGE_PREFIX + image_id, "overlay immutable reference differs")
    qual = _ref(lock["qualification_manifest"], root)
    _require(set(qual) == {"schema", "status", "repo_id", "image_content_id", "build_manifest",
        "image_admission", "client_inventory", "source_exclusion", "public_smokes", "provider_called", "native_model_qualification_inherited"}
        and qual["schema"] == QUALIFICATION_SCHEMA and qual["status"] == "PASS_PROVIDER_FREE"
        and qual["repo_id"] == spec.repo_id and qual["image_content_id"] == image_id
        and qual["build_manifest"] == lock["build_manifest"]
        and qual["provider_called"] is qual["native_model_qualification_inherited"] is False,
        "fresh provider-free image qualification is required")
    admission = _ref(qual["image_admission"], root)
    _require(set(admission) == {"status", "image_content_id", "platform", "cli_versions", "provider_called"}
        and admission["status"] == "PASS" and admission["image_content_id"] == image_id
        and admission["platform"] == "linux/arm64" and admission["provider_called"] is False
        and admission["cli_versions"] == [list(v) for v in CLI_VERSIONS], "fresh image admission/CLI evidence differs")
    known, actual = _ref(SOURCE_CLIENT_INVENTORY, root), _ref(qual["client_inventory"], root)
    _require(actual.get("entries") == known.get("entries") and actual.get("global_codex") == known.get("global_codex"),
             "overlay client bytes differ from pinned public01591 package")
    probe = _ref(qual["source_exclusion"], root)
    exclusion = probe.get("result", {}).get("source_exclusion", {})
    _require(probe.get("image") == image_id and probe.get("network") == "none"
        and probe.get("read_only") is probe.get("cleanup_proven") is True and probe.get("candidate_mounted") is False
        and type(probe.get("exit_code")) is int and probe["exit_code"] == 0
        and probe.get("script_sha256") == _sha(client_inventory_script(spec.repo_id, data_root=root).encode())
        and probe.get("result", {}).get("ok") is True
        and probe["result"].get("client_inventory") == actual,
        "no-candidate target source exclusion and client-probe join are unproven")
    from tools.rsi_memory_study.five_repo_inventory import NEW_REPO_IDS
    if spec.repo_id in NEW_REPO_IDS:
        from tools.rsi_memory_study.five_repo_image_policy import image_policy, verify_exclusion
        policy = image_policy(spec.repo_id, _ref(_parent_ref(spec), root), lambda pin: _ref(pin, root))
        _require(verify_exclusion(exclusion, policy), "exact new-five target, native-cache and harness exclusion unproven")
    else:
        _require(exclusion.get("schema") == SOURCE_EXCLUSION_SCHEMA and exclusion.get("repo_id") == spec.repo_id
            and exclusion.get("scope") == "target_package_and_known_repository_roots_only; other_repo_dependency_packages_allowed"
            and all(exclusion.get(k) is True for k in ("workspace_empty", "known_repository_roots_absent", "project_python_source_absent", "project_distribution_absent"))
            and type(exclusion.get("unexpected_source_entry_count")) is int and exclusion["unexpected_source_entry_count"] == 0
            and type(exclusion.get("native_shared_object_count")) is int
            and type(exclusion.get("pinned_pandas_version_bridge_count")) is int
            and (exclusion["native_shared_object_count"], exclusion["pinned_pandas_version_bridge_count"])
                == ((44, 1) if spec.repo_id == "pandas" else (0, 0)),
            "no-candidate legacy target source exclusion unproven")
    smokes = qual["public_smokes"]
    _require(type(smokes) is list and [p.get("task_id") for p in smokes] == list(spec.task_ids),
             "all finite pristine public tasks need a functional image smoke")
    for item in smokes:
        _require(set(item) == {"task_id", "evidence"}, "exact public smoke reference required")
        proof = _ref(item["evidence"], root)
        _require(proof.get("image") == image_id and proof.get("network") == "none"
            and proof.get("read_only") is proof.get("candidate_mounted") is proof.get("cleanup_proven") is True
            and type(proof.get("exit_code")) is int and proof["exit_code"] == 0
            and proof.get("result", {}).get("ok") is True, "public dependency/application smoke is not closed")
    return spec


def qualified_lock_payload(repo_id, *, image_content_id, build_manifest, qualification_manifest, data_root=None):
    """Construct a lock only after exact provider-free proofs already exist.

    This returns bytes-ready metadata, not an image-admission capability token.
    A caller must persist it exclusively, then obtain fresh trusted admission.
    """
    root, spec = _root(data_root), _spec(repo_id)
    lock = {"schema": SCHEMA, "status": STATUS, "repo_id": repo_id,
        "image_content_id": image_content_id, "image_reference": IMAGE_PREFIX + image_content_id
            if type(image_content_id) is str else None,
        "platform": "linux/arm64", "parent_solver_lock": _parent_ref(spec),
        "source_client_lock": dict(SOURCE_LOCK), "source_client_inventory": dict(SOURCE_CLIENT_INVENTORY),
        "public_package_metadata": dict(PUBLIC_PACKAGE_METADATA), "build_manifest": build_manifest,
        "qualification_manifest": qualification_manifest}
    _verified_materials(lock, root)
    return lock


@dataclass(frozen=True, slots=True)
class CodexImageBinding:
    repo_id: str
    image_content_id: str
    solver_lock_path: str
    solver_lock_sha256: str
    parent_solver_image_content_id: str
    parent_solver_lock_sha256: str
    build_manifest_path: str
    build_manifest_sha256: str
    qualification_manifest_path: str
    qualification_manifest_sha256: str
    data_root: Path

    def metadata(self):
        return {"schema": SCHEMA, "status": STATUS, **{name: getattr(self, name) for name in (
            "repo_id", "image_content_id", "solver_lock_path", "solver_lock_sha256",
            "parent_solver_image_content_id", "parent_solver_lock_sha256", "build_manifest_path",
            "build_manifest_sha256", "qualification_manifest_path", "qualification_manifest_sha256")},
            "image_reference": IMAGE_PREFIX + self.image_content_id, "cli_version": CLI_VERSION,
            "native_model_qualification_inherited": False}


def read_image_binding(lock_path, *, data_root=None):
    root = _root(data_root)
    path = _inside(lock_path, root)
    lock, raw = _read(path, root)
    spec = _verified_materials(lock, root)
    return CodexImageBinding(spec.repo_id, lock["image_content_id"], str(path.relative_to(root)), _sha(raw),
        spec.image_content_id, spec.solver_lock_sha256, lock["build_manifest"]["path"], lock["build_manifest"]["sha256"],
        lock["qualification_manifest"]["path"], lock["qualification_manifest"]["sha256"], root)


def validate_image_binding(binding, *, repo_spec, require_qualified=True):
    validate_repo_spec(repo_spec)
    _require(type(require_qualified) is bool and type(binding) is CodexImageBinding,
             "exact Codex image binding and boolean policy required")
    # Even False is planning-only, never a bypass for missing material/qualification.
    _require(binding.data_root == _root(None)
             and binding.repo_id == ("sympy" if repo_spec.qualification else repo_spec.repo_id)
             and read_image_binding(binding.solver_lock_path, data_root=binding.data_root) == binding,
             "stale, unqualified or cross-repository image binding")
    return binding


def _parent_admission_request(lock_path):
    from agent_memory_lab.experiment_orchestrator.memory_probe_environment import probe_solver_admission_request
    return probe_solver_admission_request(lock_path)


def _admission_request(spec, image_id, root):
    parent = _parent_admission_request(root / spec.solver_lock_path)
    _require(parent.image_reference == "agent-memory-lab-memory-probe-solver@" + spec.image_content_id
        and parent.expected_platform == "linux/arm64"
        and tuple((v.cli_id, str(v.executable_path), v.version) for v in parent.expected_cli_versions)
            == (CLI_VERSIONS[0], ("codex", "/usr/local/bin/codex", "codex-cli 0.144.1")),
        "original parent admission contract changed")
    return replace(parent, image_reference=IMAGE_PREFIX + image_id,
        expected_cli_versions=tuple(replace(v, version=CLI_VERSION) if v.cli_id == "codex" else v
                                   for v in parent.expected_cli_versions))


def prospective_image_admission_request(repo_id, *, image_content_id, build_manifest, data_root=None):
    """Declare fresh provider-free inspection after a build, before qualification.

    No token, image binding or native execution permission is returned. This
    separate producer seam breaks the inspection/smoke -> qualified-lock cycle;
    the runtime's qualified request and wrapper guards remain mandatory.
    """
    root = _root(data_root)
    spec = _verified_build(repo_id, image_content_id, build_manifest, root)
    return _admission_request(spec, image_content_id, root)


def codex_sequence_image_admission_request(lock_path, *, data_root=None):
    binding = read_image_binding(lock_path, data_root=data_root)
    return _admission_request(_spec(binding.repo_id), binding.image_content_id, binding.data_root)


def require_admitted_codex_image(image, *, binding, repo_spec):
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
    validate_image_binding(binding, repo_spec=repo_spec)
    _require(type(image) is TrustedContainerImageAdmission and image.platform == "linux/arm64"
        and image.image_content_id == binding.image_content_id
        and image.image_reference == IMAGE_PREFIX + binding.image_content_id
        and tuple((v.cli_id, str(v.executable_path), v.version) for v in image.cli_versions) == CLI_VERSIONS,
        "fresh trusted image/CLI admission does not match the qualified finite overlay")
    return binding
