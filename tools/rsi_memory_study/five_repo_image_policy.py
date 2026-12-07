"""Source-exclusion policy for new-five images; legacy probes stay byte exact.

The task interpreter must have no installed target implementation. Optional
native caches and the separate Python3.11 pytest harness are allowed only via
complete, raw-pinned file inventories committed by the canonical solver lock.
"""
from __future__ import annotations

from pathlib import PurePosixPath
import re

from tools.rsi_memory_study.five_repo_inventory import NEW_REPO_IDS

SCHEMA = "rsi-memory-v1.codex-new-five-target-source-exclusion/v1"
SCOPE = "source_free_task_interpreter; exact_native_cache_and_separate_pinned_pytest_harness_only"
CACHE_SCHEMA = "rsi-memory-v1.five-repo-native-cache-files/v1"
HARNESS_SCHEMA = "rsi-memory-v1.five-repo-harness-pytest/v1"
CACHE_ROOT = "/opt/new-five-native"
HARNESS_ROOT = "/usr/local/lib/python3.11/dist-packages"
MODULES = {"pytest": ["pytest", "_pytest"], "pylint": ["pylint"], "scikit-learn": ["sklearn"],
           "matplotlib": ["matplotlib", "mpl_toolkits", "pylab"], "astropy": ["astropy"]}
GENERATED_METADATA = {"astropy": ("astropy/version.py", "astropy/_version.py"),
                      "matplotlib": ("matplotlib/_version.py",)}
_HASH = re.compile(r"[a-f0-9]{64}\Z")


def _require(value, message):
    if not value:
        raise ValueError(message)


def _files(value):
    _require(type(value) is dict and len(value) <= 16384, "bounded exact image file inventory required")
    for relative, digest in value.items():
        _require(type(relative) is str and relative and "\\" not in relative and "\0" not in relative
                 and type(digest) is str and _HASH.fullmatch(digest), "image file path and SHA required")
        path = PurePosixPath(relative)
        _require(path.parts and not path.is_absolute() and path.as_posix() == relative and ".." not in path.parts,
                 "safe image inventory relative file required")
    return value


def image_policy(repo_id, parent_lock, read_ref):
    _require(repo_id in NEW_REPO_IDS and type(parent_lock) is dict, "explicit finite new-five parent image required")
    native_pin = parent_lock.get("new_five_native_cache")
    native = {}
    if native_pin is not None:
        value = read_ref(native_pin)
        _require(type(value) is dict and set(value) == {"schema", "repo_id", "cache_root", "files"}
                 and value["schema"] == CACHE_SCHEMA and value["repo_id"] == repo_id
                 and value["cache_root"] == CACHE_ROOT, "exact new-five native cache policy required")
        native = _files(value["files"])
        for relative in native:
            path = PurePosixPath(relative)
            _require(path.suffix == ".so" or path.name in ("registry.json", "native-manifest.json")
                     or any(relative == name or relative.endswith("/" + name)
                            for name in GENERATED_METADATA.get(repo_id, ())),
                     "native cache cannot contain ordinary target Python, source, tests, or data")
    harness_pin = parent_lock.get("new_five_harness_pytest")
    harness = {}
    if harness_pin is not None:
        _require(repo_id == "pytest", "separate pytest harness allowance is pytest-only")
        value = read_ref(harness_pin)
        _require(type(value) is dict and set(value) == {"schema", "root", "files"}
                 and value["schema"] == HARNESS_SCHEMA and value["root"] == HARNESS_ROOT,
                 "exact separate Python3.11 pytest harness policy required")
        harness = _files(value["files"])
        _require(bool(harness), "nonempty separate pytest harness inventory required")
        for relative in harness:
            first = PurePosixPath(relative).parts[0]
            _require(first in ("pytest", "_pytest") or first.startswith("pytest-") and first.endswith(".dist-info"),
                     "separate harness allowance admits only pinned pytest files")
    return {"repo_id": repo_id, "module_names": MODULES[repo_id], "native_cache_manifest": native_pin,
            "harness_pytest_manifest": harness_pin, "native_cache_files": native, "harness_pytest_files": harness}


def verify_exclusion(exclusion, policy):
    counts = {"native_shared_object_count": sum(PurePosixPath(p).suffix == ".so" for p in policy["native_cache_files"]),
        "native_cache_file_count": len(policy["native_cache_files"]),
        "generated_metadata_count": sum(p.endswith(".py") for p in policy["native_cache_files"]),
        "harness_pytest_file_count": len(policy["harness_pytest_files"]), "unexpected_source_entry_count": 0}
    return (type(exclusion) is dict and exclusion.get("schema") == SCHEMA
        and exclusion.get("repo_id") == policy["repo_id"] and exclusion.get("scope") == SCOPE
        and exclusion.get("module_aliases") == policy["module_names"]
        and exclusion.get("native_cache_manifest") == policy["native_cache_manifest"]
        and exclusion.get("harness_pytest_manifest") == policy["harness_pytest_manifest"]
        and all(exclusion.get(key) is True for key in ("workspace_empty", "known_repository_roots_absent",
            "project_python_source_absent", "project_distribution_absent", "task_interpreter_target_absent",
            "native_cache_exact", "separate_harness_exact"))
        and all(type(exclusion.get(key)) is int and exclusion[key] == count for key, count in counts.items()))


SOURCE_CHECK = r'''
    import ast
    import re
    from email.parser import BytesHeaderParser
    repo = settings['repo_id']
    aliases = settings['module_names']
    search = set(settings['search_roots'])
    if settings['include_sys_path']:
        search.update(str(pathlib.Path(p).resolve()) for p in sys.path if p and pathlib.Path(p).is_dir())
    generated_astropy_versions = {}
    def astropy_scm_version(raw):
        try:
            body = ast.parse(raw).body
            expected_targets = (('__version__', 'version'), ('__version_tuple__', 'version_tuple'))
            if len(body) != 2:
                return None
            for node, names in zip(body, expected_targets):
                if (type(node) is not ast.Assign or len(node.targets) != 2
                        or any(type(target) is not ast.Name or target.id != name
                               for target, name in zip(node.targets, names))):
                    return None
            version = ast.literal_eval(body[0].value)
            version_tuple = ast.literal_eval(body[1].value)
            if (type(version) is not str or not 1 <= len(version) <= 256 or not version[0].isdigit()
                    or type(version_tuple) is not tuple or not 1 <= len(version_tuple) <= 16
                    or any(not (type(part) is int and part >= 0 or type(part) is str and 1 <= len(part) <= 256)
                           for part in version_tuple)):
                return None
            return version
        except Exception:
            return None
    def exact_files(root, expected):
        root = pathlib.Path(root)
        actual = {}
        if root.is_symlink() or root.exists() and not root.is_dir():
            return False
        if root.exists():
            for path in sorted(root.rglob('*')):
                if path.is_symlink():
                    return False
                if path.is_file():
                    assert len(actual) < 16384 and path.stat().st_size <= 268435456
                    relative = path.relative_to(root).as_posix()
                    raw = path.read_bytes()
                    actual[relative] = hashlib.sha256(raw).hexdigest()
                    if repo == 'astropy' and (relative == 'astropy/_version.py' or relative.endswith('/astropy/_version.py')):
                        if len(raw) > 4096:
                            return False
                        version = astropy_scm_version(raw)
                        if version is None:
                            return False
                        generated_astropy_versions[relative] = version
        return actual == expected
    native_ok = exact_files(settings['native_cache_root'], settings['native_cache_files'])
    if native_ok and generated_astropy_versions:
        try:
            native_root = pathlib.Path(settings['native_cache_root'])
            registry = json.loads((native_root / 'registry.json').read_bytes())
            for relative, version in generated_astropy_versions.items():
                directory = pathlib.PurePosixPath(relative).parent.parent.as_posix()
                manifest = json.loads((native_root / directory / 'native-manifest.json').read_bytes())
                matches = [row for row in registry['builds'] if row['package'] == 'astropy' and row['directory'] == directory]
                if (not matches or manifest['package'] != 'astropy' or manifest['public_generated_version'] != version
                        or manifest['generated_metadata_files'].get('astropy/_version.py') != settings['native_cache_files'][relative]
                        or hashlib.sha256(json.dumps(manifest['native_inputs'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                           != manifest['native_input_sha256']
                        or any(row['public_generated_version'] != version or row['native_inputs'] != manifest['native_inputs']
                               or row['native_input_sha256'] != manifest['native_input_sha256'] for row in matches)):
                    native_ok = False
        except Exception:
            native_ok = False
    harness_root = pathlib.Path(settings['harness_root'])
    harness_actual = {}
    for directory in ('pytest', '_pytest', *sorted(p.name for p in harness_root.glob('pytest-*.dist-info'))):
        root = harness_root / directory
        if root.is_symlink():
            harness_actual['symlink:' + directory] = 'invalid'
        elif root.exists():
            for path in sorted(root.rglob('*')):
                if path.is_symlink():
                    harness_actual['symlink:' + str(path)] = 'invalid'
                elif path.is_file():
                    assert len(harness_actual) < 16384 and path.stat().st_size <= 268435456
                    harness_actual[path.relative_to(harness_root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    harness_ok = (harness_actual == settings['harness_pytest_files']) if repo == 'pytest' else not settings['harness_pytest_files']
    bad = []
    distribution_absent = True
    def canonical_distribution_name(name):
        return re.sub(r'[-_.]+', '-', name).lower()
    distribution_names = {canonical_distribution_name(name) for name in (repo, repo.replace('-', ''), *aliases)}
    def distribution_identities(entry, suffix):
        assert not entry.is_symlink()
        stem = entry.name[:-len(suffix)]
        # Standard dist-info basenames escape separators within the project
        # name as underscores; the first hyphen separates its version.
        names = {canonical_distribution_name(stem), canonical_distribution_name(stem.partition('-')[0])}
        metadata = [entry / 'METADATA', entry / 'PKG-INFO'] if entry.is_dir() else [entry] if suffix == '.egg-info' else []
        for path in metadata:
            if path.exists() or path.is_symlink():
                assert not path.is_symlink() and path.is_file() and path.stat().st_size <= 16777216
                headers = BytesHeaderParser().parsebytes(path.read_bytes())
                names.update(canonical_distribution_name(name) for name in headers.get_all('Name', []))
        return names
    for directory in sorted(search):
        site = pathlib.Path(directory)
        if not site.is_dir():
            continue
        separate_harness = repo == 'pytest' and site == harness_root and harness_ok
        for alias in aliases:
            for name in (alias, alias + '.py', alias + '.pyc'):
                candidate = site / name
                if candidate.exists() or candidate.is_symlink():
                    if not separate_harness or alias not in ('pytest', '_pytest') or name != alias:
                        bad.append(str(candidate))
        for entry in site.iterdir():
            suffix = next((suffix for suffix in ('.dist-info', '.egg-info', '.egg-link')
                           if entry.name.lower().endswith(suffix)), None)
            if suffix and distribution_identities(entry, suffix) & distribution_names:
                if not separate_harness or not entry.name.startswith('pytest-') or not entry.name.endswith('.dist-info'):
                    distribution_absent = False
    workspace = pathlib.Path(settings['workspace'])
    workspace_empty = not workspace.exists() or workspace.is_dir() and not any(workspace.iterdir())
    roots_absent = all(not pathlib.Path(p).exists() for p in settings['repository_roots'])
    exclusion = {'schema': settings['source_exclusion_schema'], 'repo_id': repo, 'scope': settings['source_exclusion_scope'],
        'module_aliases': aliases, 'native_cache_manifest': settings['native_cache_manifest'],
        'harness_pytest_manifest': settings['harness_pytest_manifest'], 'workspace_empty': bool(workspace_empty),
        'known_repository_roots_absent': roots_absent, 'project_python_source_absent': not bad and native_ok,
        'project_distribution_absent': distribution_absent, 'task_interpreter_target_absent': not bad,
        'native_cache_exact': native_ok, 'separate_harness_exact': harness_ok,
        'unexpected_source_entry_count': len(bad), 'native_cache_file_count': len(settings['native_cache_files']),
        'native_shared_object_count': sum(pathlib.PurePosixPath(p).suffix == '.so' for p in settings['native_cache_files']),
        'generated_metadata_count': sum(p.endswith('.py') for p in settings['native_cache_files']),
        'harness_pytest_file_count': len(settings['harness_pytest_files'])}
    result['source_exclusion'] = exclusion
    result['ok'] = bool(workspace_empty and roots_absent and not bad and distribution_absent and native_ok and harness_ok)
'''


def inventory_program(legacy_program, settings, policy):
    prefix, remainder = legacy_program.split("    repo = settings['repo_id']\n", 1)
    _, suffix = remainder.split("except Exception as error:\n", 1)
    settings = {**settings, **policy, "source_exclusion_schema": SCHEMA, "source_exclusion_scope": SCOPE,
                "native_cache_root": CACHE_ROOT, "harness_root": HARNESS_ROOT}
    return (prefix + SOURCE_CHECK + "except Exception as error:\n" + suffix).replace("__SETTINGS_LITERAL__", repr(settings))
