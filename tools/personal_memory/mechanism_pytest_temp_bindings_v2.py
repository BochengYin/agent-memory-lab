"""Opt-in role-local pytest temp equipment for a separately admitted epoch."""

from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tomllib
from types import SimpleNamespace

from .mechanism_environment_bindings import EnvironmentBindings, repo_matrix_solvers
from .mechanism_protocol_bindings import _bound, _ordinary
from .mechanism_search_bindings import SearchBindings
from .validation_evidence_v2 import ValidationSession


_PLUGIN = "aml_owned_pytest_temp"
_STARTUP_FILE = "sitecustomize.py"
_PLUGIN_FILE = f"{_PLUGIN}.py"
_FILESYSTEM = "permissions.rsi-public-repo.filesystem="
_BASE_DIGEST = "cdab56934f8bd41f2d510982863bbca05cf1cee2da38ffae37a22bbe9b0cc404"
_EXTENSION_SCHEMA = "personal-memory/owned-pytest-temp-extension/v1"
_BINDING_SCHEMA = "personal-memory/owned-pytest-temp-binding/v1"
_ROLES = {"implementation", "review"}


def _digest(raw):
    return sha256(raw).hexdigest()


def _directory(path, *, mode=None):
    path = Path(path)
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("an exact canonical directory is required")
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or (mode is not None and
            (stat.S_IMODE(info.st_mode) != mode or info.st_uid != os.getuid()))):
        raise ValueError("wrong directory ownership, type or mode")
    return path, info


def _disjoint(left, right):
    return not (left.is_relative_to(right) or right.is_relative_to(left))


def _write_receipt(path, record):
    fd = os.open(_ordinary(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(record, stream, sort_keys=True)
        stream.write("\n")


@dataclass(frozen=True)
class ExtensionCapsule:
    """The ordinary, read-only two-file capsule, outside the public dependency capsule."""

    root: Path
    startup_sha256: str
    plugin_sha256: str

    def verify(self):
        _directory(self.root, mode=0o555)
        pins = {_STARTUP_FILE: self.startup_sha256, _PLUGIN_FILE: self.plugin_sha256}
        if {entry.name for entry in self.root.iterdir()} != set(pins):
            raise ValueError("the extension capsule must contain only its two committed files")
        for name, digest in pins.items():
            file = self.root / name
            info = file.lstat()
            if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                    or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o444
                    or info.st_uid != os.getuid() or not 0 < info.st_size <= 65536
                    or _digest(file.read_bytes()) != digest):
                raise ValueError("the extension capsule source or ownership commitment differs")

    def commitment(self):
        return {"capsule_path": str(self.root), "startup_sha256": self.startup_sha256,
                "plugin_sha256": self.plugin_sha256}


@dataclass(frozen=True)
class RoleTempContext:
    capsule: ExtensionCapsule
    workspace: Path
    role: str
    scratch: Path
    scratch_identity: str

    @classmethod
    def create(cls, capsule, workspace, role, scratch_parent):
        if role not in _ROLES:
            raise ValueError("an existing solver role is required")
        capsule.verify()
        workspace, _ = _directory(workspace)
        parent, _ = _directory(scratch_parent, mode=0o700)
        if not all(_disjoint(a, b) for a, b in ((parent, workspace), (parent, capsule.root),
                                               (workspace, capsule.root))):
            raise ValueError("workspace, capsule and scratch parent must be disjoint")
        scratch = parent / role
        scratch.mkdir(mode=0o700, exist_ok=False)
        _, info = _directory(scratch, mode=0o700)
        return cls(capsule, workspace, role, scratch, f"{info.st_dev}:{info.st_ino}")

    def verify(self):
        self.capsule.verify()
        _directory(self.workspace)
        _, info = _directory(self.scratch, mode=0o700)
        if (self.role not in _ROLES or self.scratch.name != self.role
                or f"{info.st_dev}:{info.st_ino}" != self.scratch_identity
                or not _disjoint(self.scratch, self.workspace) or not _disjoint(self.scratch, self.capsule.root)):
            raise ValueError("the role scratch binding differs")

    def environment_delta(self, baseline):
        self.verify()
        old_paths = baseline.get("PYTHONPATH", "").split(os.pathsep)
        overlay = {
            "AML_OWNED_PYTEST_CAPSULE": str(self.capsule.root),
            "AML_OWNED_PYTEST_STARTUP_SHA256": self.capsule.startup_sha256,
            "AML_OWNED_PYTEST_PLUGIN_SHA256": self.capsule.plugin_sha256,
            "AML_OWNED_PYTEST_WORKSPACE": str(self.workspace),
            "AML_OWNED_PYTEST_SCRATCH": str(self.scratch),
            "AML_OWNED_PYTEST_SCRATCH_DEVINO": self.scratch_identity,
            "AML_OWNED_PYTEST_ROLE": self.role,
            "PYTEST_PLUGINS": _PLUGIN,
        }
        if (old_paths[0] != str(self.workspace) or len(set(old_paths)) != len(old_paths)
                or set(overlay).intersection(baseline) or "PYTHONSAFEPATH" in baseline
                or any(baseline.get(key) != "1" for key in
                       ("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTHONDONTWRITEBYTECODE", "PYTHONNOUSERSITE"))):
            raise ValueError("the original process environment has a conflicting startup binding")
        for entry in old_paths:
            path, _ = _directory(entry)
            if not _disjoint(path, self.capsule.root) or not _disjoint(path, self.scratch):
                raise ValueError("the extension must be disjoint from the original import path")
        return {**overlay, "PYTHONPATH": os.pathsep.join([str(self.capsule.root), *old_paths])}

    def child_environment(self, baseline):
        return {**baseline, **self.environment_delta(baseline)}

    def permission_options(self, argv):
        self.verify()
        index, = [index for index, token in enumerate(argv) if token.startswith(_FILESYSTEM)]
        original = argv[index][len(_FILESYSTEM):]
        if index == 0 or argv[index - 1] != "-c" or not original.startswith("{") or not original.endswith("}"):
            raise ValueError("the expected filesystem configuration stanza is missing")
        table = tomllib.loads("filesystem=" + original)["filesystem"]
        grants = {str(self.capsule.root): "read", str(self.scratch): "write"}
        peer_role = "review" if self.role == "implementation" else "implementation"
        peer_scratch = self.scratch.parent / peer_role
        additions = {**grants, str(peer_scratch): "deny"}
        if set(additions).intersection(table) or any(
                name.startswith("/") and value == "deny" and not _disjoint(Path(name), Path(path))
                for name, value in table.items() for path in grants):
            raise ValueError("the extension conflicts with an original filesystem permission")
        appended = ", ".join(f"{json.dumps(path, ensure_ascii=False)}={json.dumps(mode)}" for path, mode in additions.items())
        updated = original[:-1] + ", " + appended + "}"
        if tomllib.loads("filesystem=" + updated)["filesystem"] != {**table, **additions}:
            raise ValueError("the filesystem amendment differs from the two grants and exact peer deny")
        amended = list(argv)
        amended[index] = _FILESYSTEM + updated
        return amended


class TempIsolationSession(ValidationSession):
    """Run the original V2 validation protocol with an explicitly bound temp context."""

    def __init__(self, workspace, evidence_root, python_path, sandbox_prefix, role, *, temp_context,
                 temp_extension_ref=None, base_environment_ref=None, **kwargs):
        self.temp_context = temp_context
        self.temp_extension_ref = temp_extension_ref
        self.base_environment_ref = base_environment_ref
        if Path(workspace).resolve(strict=True) != temp_context.workspace or role != temp_context.role:
            raise ValueError("the validation session must use its own role temp context")
        # V2 normalizes the original prefix and delegates env validation to the override below.
        super().__init__(workspace, evidence_root, python_path, sandbox_prefix, role, **kwargs)
        self.sandbox_prefix = tuple(temp_context.permission_options(self.sandbox_prefix))

    def _environment_for(self, override):
        baseline = super()._environment_for(override)
        self.temp_environment_delta = self.temp_context.environment_delta(baseline)
        return {**baseline, **self.temp_environment_delta}

    def start(self):
        super().start()
        try:
            _write_receipt(self.evidence_root / "pytest-temp-session.json", {
                "schema": _BINDING_SCHEMA, "kind": "mediated_environment_bound",
                "session_id": self.session_id, "role": self.role,
                "capsule": self.temp_context.capsule.commitment(),
                "base_environment": self.base_environment_ref,
                "pytest_temp_extension": self.temp_extension_ref,
                "environment_delta": self.temp_environment_delta,
                "sandbox_prefix_sha256": _digest(json.dumps(self.sandbox_prefix).encode()),
                "loaded_origin_or_effective_temp_inferred": False,
            })
        except BaseException:
            with suppress(Exception):
                self.finalize()
            with suppress(Exception):
                self.cleanup_workspace()
            raise

    def _spawn(self, payload):
        self.temp_context.verify()
        return super()._spawn(payload)


class PytestTempBindings(SearchBindings):
    """Reuse original role input, driver, observer, service and evaluator bodies."""

    def __init__(self, *args, temp_extension_ref, temp_scratch_parent, **kwargs):
        super().__init__(*args, **kwargs)
        self.base_environment_ref = {"path": str(self.environment_manifest), "sha256": _BASE_DIGEST}
        if _digest(self.environment_manifest.read_bytes()) != _BASE_DIGEST:
            raise ValueError("this extension requires the original frozen base environment")
        path = _ordinary(temp_extension_ref["path"])
        raw = path.read_bytes()
        if _digest(raw) != temp_extension_ref["sha256"]:
            raise ValueError("pytest temp extension commitment differs")
        value = json.loads(raw)
        if (set(value) != {"schema", "base_environment_sha256", "capsule_path", "startup_sha256", "plugin_sha256"}
                or value["schema"] != _EXTENSION_SCHEMA or value["base_environment_sha256"] != _BASE_DIGEST):
            raise ValueError("an exact separately pinned pytest temp extension is required")
        self.temp_capsule = ExtensionCapsule(Path(value["capsule_path"]), value["startup_sha256"], value["plugin_sha256"])
        self.temp_capsule.verify()
        self.temp_extension_ref = {"path": str(path), "sha256": temp_extension_ref["sha256"]}
        self.temp_scratch_parent = Path(temp_scratch_parent)
        self._temp_context = None
        self._temp_submission = None

    def run_role(self, provider, workspace, public_task_text, role, memory_text, seconds):
        if self._temp_context is not None:
            raise ValueError("concurrent roles cannot share the same temp binding")
        workspace = Path(workspace).resolve(strict=True)
        context = RoleTempContext.create(self.temp_capsule, workspace, role, self.temp_scratch_parent)

        def session_factory(*args, **kwargs):
            return TempIsolationSession(*args, temp_context=context, temp_extension_ref=self.temp_extension_ref,
                                        base_environment_ref=self.base_environment_ref, **kwargs)

        run = _bound(EnvironmentBindings.run_role, ValidationSession=session_factory)
        self._temp_context = context
        try:
            terminal = run(self, provider, workspace, public_task_text, role, memory_text, seconds)
            context.verify()
            if self._temp_submission is None:
                raise ValueError("native role returned without its temp environment submission")
            _write_receipt(self.evidence_root.parent / "verification" / role / "pytest-temp-native-submission.json",
                           {**self._temp_submission, "role_stdin_sha256": terminal["stdin_sha256"]})
            return terminal
        finally:
            self._temp_context = None
            self._temp_submission = None

    def _configured_run(self, arguments, *, cwd, environment=None, **kwargs):
        context = self._temp_context
        if context is None or Path(cwd).resolve(strict=True) != context.workspace:
            raise ValueError("native submission needs the exact active role workspace")

        def submit(configured, *, cwd, environment, **run_kwargs):
            delta = context.environment_delta(environment)
            permissions = context.permission_options(configured)
            stanza, = [token for token in permissions if token.startswith(_FILESYSTEM)]
            if self._temp_submission is not None:
                raise ValueError("one native transport submission per role is required")
            result = repo_matrix_solvers._run(permissions, cwd=cwd, environment={**environment, **delta}, **run_kwargs)
            self._temp_submission = {
                "schema": _BINDING_SCHEMA, "kind": "native_environment_submitted",
                "role": context.role, "base_environment": self.base_environment_ref,
                "pytest_temp_extension": self.temp_extension_ref,
                "environment_delta": delta, "filesystem_stanza_sha256": _digest(stanza.encode()),
                "original_transport_exit_code": result["exit_code"],
                "loaded_origin_or_effective_temp_inferred": False,
            }
            return result

        configured = _bound(EnvironmentBindings._configured_run, repo_matrix_solvers=SimpleNamespace(_run=submit))
        return configured(self, arguments, cwd=cwd, environment=environment, **kwargs)
