"""Candidate-first native loading with exact public build-input binding.

The image contains no scientific-project Python implementation. Its binary cache
is usable only for identical native inputs. Changed native inputs are rebuilt
from a complete copy of the current mounted candidate, with no network access.
"""
from __future__ import annotations

import hashlib
import importlib.abc
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import types

ROOT = Path("/workspace")
REGISTRY = Path("/opt/new-five-native/registry.json")
SUFFIXES = {".pyx", ".pxd", ".pxi", ".c", ".h", ".cpp", ".hpp", ".cc", ".f", ".f90"}
BUILD_NAMES = {"setup.py", "setup.cfg", "pyproject.toml", "meson.build", "setupext.py"}
PYLINT_ASTROID_TEST_PINS = {"2.9.3", "2.11.2", "2.11.4", "2.11.5", "2.11.6", "2.12.2", "3.0.0a8"}


def generated_version(public_version, base_commit, explicit_version=None):
    """Require the exact source-derived version, never a dataset version label."""
    from packaging.version import Version
    if explicit_version is None:
        raise ValueError("an explicit source-derived version is required; dataset labels cannot determine SCM versions")
    value = explicit_version
    if not isinstance(value, str) or not re.match(r"^\d", value):
        raise ValueError("generated version must have explicit public provenance")
    Version(value)
    return value


def native_inputs(root):
    result = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in {".git", "build", "dist", "__pycache__", ".pytest_cache", "test", "tests", "doc", "docs", "examples"} for part in relative.parts):
            continue
        if not path.is_file() or path.is_symlink():
            continue
        if (path.suffix.lower() in SUFFIXES or path.name in BUILD_NAMES or path.name == "setup_package.py"
                or ("_build_utils" in relative.parts and path.suffix == ".py")):
            result[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def fingerprint(inputs):
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def registered_pytest_metadata(root=ROOT):
    metadata = Path("/opt/new-five-runtime/pytest-version-metadata.json")
    rows = json.loads(metadata.read_text())["versions"] if metadata.is_file() else []
    matching = [row for row in rows if row["build_input_sha256"] == fingerprint(native_inputs(root))]
    if (root / ".git").is_dir():
        revision = subprocess.run(["/usr/bin/git", "-c", "safe.directory=/workspace", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            capture_output=True, text=True, timeout=5,
            env={"PATH": "/usr/bin:/bin", "HOME": "/tmp", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        exact = [row for row in matching if row.get("repository_revision") == revision.stdout.strip() or row["base_commit"] == revision.stdout.strip()]
        if exact:
            matching = exact
    if not matching:
        raise RuntimeError("candidate pytest version metadata is not bound to its public build inputs")
    return matching[0]


def public_pylint_requirement(root, name):
    for filename in ("pyproject.toml", "setup.cfg"):
        path = root / filename
        if not path.is_file():
            continue
        matches = re.findall(r'(?:^\s*|["\'])(' + re.escape(name) + r'\s*[<>=!~][^"\'\n]+)', path.read_text(), re.M)
        if matches:
            return matches[0]
    return ""


class NativeFinder(importlib.abc.MetaPathFinder):
    def __init__(self, repository_root, package, registry):
        self.repository_root, self.package, self.registry = repository_root, package, registry
        self.native_root = None

    def _resolve(self):
        if self.native_root is not None:
            return self.native_root
        current = native_inputs(self.repository_root)
        identity = fingerprint(current)
        matches = [row for row in self.registry if row["native_input_sha256"] == identity]
        if matches:
            selected = matches[0]
            self.native_root = Path("/opt/new-five-native") / selected["directory"]
            if selected["native_inputs"] != current:
                raise RuntimeError("native cache input manifest differs")
        else:
            destination = Path("/rsi-native-build/new-five-native-rebuild") / identity
            receipt = destination / "native-manifest.json"
            if not receipt.is_file():
                destination.parent.mkdir(parents=True, exist_ok=True)
                log = destination.parent / (identity + ".build.raw")
                with log.open("wb") as stream:
                    arguments = [sys.executable, "-B", "/opt/new-five-runtime/native_build.py",
                        "--source", str(self.repository_root), "--output", str(destination),
                        "--package", self.package, "--base-commit", "candidate-rebuild"]
                    if self.registry:
                        nearest = max(self.registry, key=lambda row: sum(current.get(key) == value for key, value in row["native_inputs"].items()))
                        if nearest.get("public_generated_version"):
                            arguments += ["--generated-version", nearest["public_generated_version"]]
                    try:
                        completed = subprocess.run(arguments,
                            stdout=stream, stderr=subprocess.STDOUT, timeout=120,
                            env={**os.environ, "RSI_NATIVE_BUILD_ACTIVE": "1", "TMPDIR": "/rsi-native-build",
                                 "LOKY_MAX_CPU_COUNT": "2"})
                    except subprocess.TimeoutExpired:
                        raise RuntimeError("current candidate native build exceeded its 120-second quality budget; stale binaries were refused") from None
                if completed.returncode:
                    raise RuntimeError("current candidate native build failed; stale cached binaries were refused")
            manifest = json.loads(receipt.read_text())
            if manifest["native_input_sha256"] != identity or manifest["native_inputs"] != current:
                raise RuntimeError("candidate changed during native rebuild")
            self.native_root = destination
        return self.native_root

    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith(self.package + ".") or self.package not in sys.modules:
            return None
        relative = Path(*fullname.split("."))
        native = self._resolve()
        for suffix in importlib.machinery.EXTENSION_SUFFIXES:
            source = native / (str(relative) + suffix)
            if source.is_file():
                return importlib.util.spec_from_file_location(fullname, source)
        # Build-generated version metadata is admitted separately; no ordinary
        # package Python implementation is permitted in the binary cache.
        if fullname in {"astropy.version", "astropy._version", "matplotlib._version"}:
            source = native / (str(relative) + ".py")
            if source.is_file():
                return importlib.util.spec_from_file_location(fullname, source)
        return None


def install():
    if os.environ.get("RSI_NATIVE_BUILD_ACTIVE") == "1" or not ROOT.is_dir():
        return
    for relative in ("src", "lib", "."):
        candidate = ROOT / relative
        if candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))
    if (ROOT / "src/_pytest/__init__.py").is_file() and not (ROOT / "src/_pytest/_version.py").is_file():
        metadata = registered_pytest_metadata()
        value = metadata["version"]
        module = types.ModuleType("_pytest._version")
        module.version = value
        module.__version__ = value
        module.version_tuple = tuple(int(part) for part in value.split("+")[0].split(".") if part.isdigit())
        module.__version_tuple__ = module.version_tuple
        sys.modules["_pytest._version"] = module
        # Normal import machinery also binds a loaded child to its parent.
        # Pre-registering a generated module bypasses that step, so reproduce
        # the same namespace binding using only the mounted candidate package.
        __import__("_pytest")._version = module
        # pytest's own public tests inspect distribution entry points. Generate
        # metadata only, conditional on a mounted registered candidate; target
        # Python implementation remains absent from this dependency image.
        distribution_root = Path("/tmp/new-five-pytest-metadata") / metadata["build_input_sha256"]
        distribution = distribution_root / ("pytest-" + value + ".dist-info")
        distribution.mkdir(parents=True, exist_ok=True)
        (distribution / "METADATA").write_text("Metadata-Version: 2.1\nName: pytest\nVersion: " + value + "\n")
        (distribution / "entry_points.txt").write_text("[console_scripts]\npy.test = pytest:console_main\npytest = pytest:console_main\n")
        if str(distribution_root) not in sys.path:
            sys.path.append(str(distribution_root))
    if (ROOT / "pylint/__init__.py").is_file():
        metadata = "\n".join(path.read_text() for path in (ROOT / "pyproject.toml", ROOT / "setup.cfg") if path.is_file())
        minimum = re.search(r"astroid\s*>=\s*(\d+)\.(\d+)", metadata)
        test_requirements = ROOT / "requirements_test_min.txt"
        exact = re.search(r"^astroid==([A-Za-z0-9.]+)", test_requirements.read_text(), re.M) if test_requirements.is_file() else None
        if exact or minimum:
            if exact:
                version = exact.group(1)
                if version not in PYLINT_ASTROID_TEST_PINS:
                    raise RuntimeError("Pylint exact public test dependency pin is outside the finite image contract")
            else:
                major, minor = map(int, minimum.groups())
                version = "3.0.0a8" if major >= 3 else "2.12.2" if minor >= 12 else "2.11.6" if minor >= 11 else "2.9.3"
            prefix = Path("/opt/new-five-astroid") / version
            if not (prefix / "astroid/__init__.py").is_file():
                raise RuntimeError("registered Pylint dependency version is unavailable")
            sys.path.insert(0, str(prefix))
        mccabe_requirement = public_pylint_requirement(ROOT, "mccabe")
        if re.search(r"<\s*0\.7", mccabe_requirement):
            prefix = Path("/opt/new-five-pylint-extras/mccabe-0.6.1")
            if not (prefix / "mccabe.py").is_file():
                raise RuntimeError("the public Pylint mccabe runtime bound requires its pinned 0.6.1 prefix")
            sys.path.insert(0, str(prefix))
        test_requirements = ROOT / "requirements_test.txt"
        if test_requirements.is_file() and re.search(r"^pytest-xdist\s*~=\s*3\.3", test_requirements.read_text(), re.M):
            prefix = Path("/opt/new-five-pylint-extras/xdist-3.3.1")
            if not (prefix / "xdist/__init__.py").is_file():
                raise RuntimeError("the public Pylint xdist declaration requires its pinned 3.3.1 prefix")
            sys.path.insert(0, str(prefix))
    if not REGISTRY.is_file():
        return
    rows = json.loads(REGISTRY.read_text())["builds"]
    for package, relative in (("sklearn", "sklearn"), ("matplotlib", "lib/matplotlib"), ("astropy", "astropy")):
        if (ROOT / relative / "__init__.py").is_file():
            matching = [row for row in rows if row["package"] == package]
            sys.meta_path.append(NativeFinder(ROOT, package, matching))
