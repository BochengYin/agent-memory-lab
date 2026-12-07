"""Trusted, local validation executions over a workspace request queue.

Only scripts registered through this service are covered. CLI text, reasoning,
claimed phases and model-reported results are never used as execution evidence.
Importing this module creates no process, service, workspace or credential read.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import selectors
import shlex
import shutil
import signal
import stat
import subprocess
import threading
import time
import uuid

from tools.memory_rule_search.repo_failure_diagnostics import _scrub


SCHEMA = "personal-memory/validation-evidence/v2"
QUEUE_NAME = ".lab_validation"
MAX_SCRIPT_BYTES = 2 * 1024 * 1024
MAX_REQUEST_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
MAX_CHECKS = 32
MAX_RUNS = 256
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_REQUEST_ID = re.compile(r"[0-9a-f]{32}\.json\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_AUTHORIZATION = re.compile(
    r"(?i)\b(?:authorization|proxy-authorization)\s*[:=]\s*(?:bearer|basic)\s+[^\s'\"),;]+"
)

# This client has no authority to report an execution result. The host opens the
# public script, freezes it, executes it and owns the separate evidence journal.
_CLIENT_SOURCE = r'''"""Standalone client for the local validation host service."""
import argparse
import json
import os
from pathlib import Path
import sys
import time
import uuid

def main():
    root = Path(__file__).resolve().parent
    owner = json.loads((root / "owner.json").read_text())
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    register = sub.add_parser("register")
    register.add_argument("check_id")
    register.add_argument("script")
    register.add_argument("--expected", required=True)
    register.add_argument("--mode", choices=("python", "pytest"), default="python")
    run = sub.add_parser("run")
    run.add_argument("check_id")
    args = parser.parse_args()
    request_id = uuid.uuid4().hex
    request = {"request_id": request_id, "session_id": owner["session_id"],
               "operation": args.operation, "check_id": args.check_id}
    if args.operation == "register":
        request.update(script=args.script, expected=args.expected, mode=args.mode)
    temporary = root / "requests" / (request_id + ".tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(request, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.rename(root / "requests" / (request_id + ".json"))
    response = root / "responses" / (request_id + ".json")
    deadline = time.monotonic() + 70
    while time.monotonic() < deadline:
        if response.is_file() and not response.is_symlink():
            document = json.loads(response.read_text())
            if document.get("request_id") != request_id:
                raise SystemExit("validation response identity differs")
            print(json.dumps(document, ensure_ascii=False))
            code = document.get("exit_code")
            if document.get("ok") is not True:
                return 1
            if document.get("complete") is not True:
                return 124
            return code if type(code) is int and 0 <= code <= 125 else 1
        time.sleep(0.05)
    print(json.dumps({"ok": False, "status": "client_wait_timeout", "request_id": request_id}))
    return 124

if __name__ == "__main__":
    raise SystemExit(main())
'''


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("utf-8")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _redact(text, secret_filter):
    # Registered values can span lines. Apply that filter before normalizing
    # common credentials; consume authorization schemes together with their
    # value so a generic key/value matcher cannot leave the token behind.
    if secret_filter is not None:
        text = secret_filter.filter_text(text)
        if type(text) is not str:
            raise ValueError("registered secret filter returned non-text")
    return _scrub(_AUTHORIZATION.sub("[REDACTED_SECRET]", text), None)


def _write(path: Path, raw: bytes, *, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _read_regular(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    return _read_open_fd(fd, limit)


def _read_open_fd(fd, limit):
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("bounded regular validation input required")
        raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("validation input exceeds its quota")
        return raw


def _read_at(directory_fd, name, limit):
    return _read_open_fd(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd), limit)


def _read_beneath(directory_fd, parts, limit):
    current = os.dup(directory_fd)
    try:
        for component in parts[:-1]:
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            os.close(current)
            current = next_fd
        return _read_at(current, parts[-1], limit)
    finally:
        os.close(current)


def _write_at(directory_fd, name, raw, mode=0o600):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 mode, dir_fd=directory_fd)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _ordinary(path: Path) -> Path:
    path = Path(path).absolute()
    if ".." in path.parts or any(entry.is_symlink() for entry in (path, *path.parents)):
        raise ValueError("ordinary validation path required")
    return path


def snapshot_workspace(workspace: Path) -> str:
    """Hash public files and link identities without following any link."""
    workspace = Path(workspace)
    rows = []
    total_bytes = 0
    excluded = {"__pycache__", ".pytest_cache", ".git"}
    for parent, directories, files, directory_fd in os.fwalk(workspace, follow_symlinks=False):
        parent = Path(parent)
        directories[:] = sorted(name for name in directories
                                if name not in excluded and not (parent == workspace and name == QUEUE_NAME))
        for name in sorted([*directories, *files]):
            if name in excluded:
                continue
            path = parent / name
            relative = path.relative_to(workspace).as_posix()
            info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                rows.append((relative, "link", _sha(os.fsencode(os.readlink(name, dir_fd=directory_fd)))))
            elif stat.S_ISREG(info.st_mode):
                total_bytes += info.st_size
                if total_bytes > 512 * 1024 * 1024:
                    raise ValueError("public snapshot byte quota exceeded")
                digest = hashlib.sha256()
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
                with os.fdopen(fd, "rb") as stream:
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                rows.append((relative, "file", info.st_size, digest.hexdigest()))
            elif stat.S_ISDIR(info.st_mode):
                rows.append((relative, "directory"))
            else:
                raise ValueError("unsupported public snapshot entry")
            if len(rows) > 200_000:
                raise ValueError("public snapshot entry quota exceeded")
    return _sha(_json(sorted(rows)))


def common_instructions(python_path) -> str:
    python = shlex.quote(str(Path(python_path)))
    return (
        "Use the local validation recorder for verification. Put public check scripts in "
        ".lab_validation/checks/<check_id>.py. Before editing, register a check and its "
        "public-contract expectation; registration immediately runs the frozen script:\n"
        f"{python} .lab_validation/client.py register CHECK_ID .lab_validation/checks/foo.py "
        "--expected 'EXPECTED OBSERVABLE BEHAVIOR' [--mode python|pytest]\n"
        "After editing, rerun the exact registered script and expectation:\n"
        f"{python} .lab_validation/client.py run CHECK_ID\n"
        "Use a new ID for a different check. Registration freezes the submitted bytes; "
        "editing that script afterward does not change reruns. Do not edit the client, "
        "owner, requests or responses. Report failures, blocked checks and missing evidence. "
        "Free-shell checks are outside the recorder's complete-evidence scope. "
        "Recorder output is execution evidence, not proof of semantic memory use."
    )


@dataclass
class _Check:
    check_id: str
    script: bytes
    expected: str
    mode: str
    source_path: str
    script_sha256: str
    expected_sha256: str
    registration_sequence: int
    registration_snapshot: str


class ValidationSession:
    def __init__(self, workspace, evidence_root, python_path, sandbox_prefix, role, *,
                 secret_filter=None, check_timeout_seconds=45, snapshot_fn=None,
                 environment_override=None, output_limit_bytes=MAX_OUTPUT_BYTES):
        self.workspace = Path(workspace).resolve(strict=True)
        if not self.workspace.is_dir():
            raise ValueError("validation needs an existing public workspace")
        self.evidence_root = _ordinary(Path(evidence_root))
        if (self.evidence_root.is_relative_to(self.workspace)
                or self.workspace.is_relative_to(self.evidence_root)):
            raise ValueError("trusted evidence and public workspace must be disjoint")
        self.python_path = Path(python_path)
        if not self.python_path.is_absolute() or not self.python_path.is_file():
            raise ValueError("an exact absolute Python runtime is required")
        if type(sandbox_prefix) not in (tuple, list) or any(type(x) is not str or not x or "\0" in x for x in sandbox_prefix):
            raise ValueError("sandbox prefix must be an explicit argv sequence")
        self.sandbox_prefix = tuple(x.replace("{workspace}", str(self.workspace)) for x in sandbox_prefix)
        if role not in ("implementation", "review"):
            raise ValueError("an explicit native role is required")
        if type(check_timeout_seconds) not in (int, float) or not 0 < check_timeout_seconds <= 60:
            raise ValueError("validation deadline must be positive and at most 60 seconds")
        if type(output_limit_bytes) is not int or not 1 <= output_limit_bytes <= MAX_OUTPUT_BYTES:
            raise ValueError("validation output quota exceeds the fixed maximum")
        self.role, self.secret_filter = role, secret_filter
        self.check_timeout_seconds, self.output_limit_bytes = check_timeout_seconds, output_limit_bytes
        self.snapshot_fn = snapshot_fn or snapshot_workspace
        self.queue_root = self.workspace / QUEUE_NAME
        self.session_id = uuid.uuid4().hex
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._thread = self._active = None
        self._started = self._finalized = False
        self._sequence = 0
        self._seen = set()
        self._checks, self._runs, self._issues, self._events = {}, [], [], []
        self._environment = self._environment_for(environment_override or {})
        self._final_result = None
        self._fds = {}

    def _environment_for(self, override):
        allowed = {"PATH", "PYTHONPATH", "PYTHONNOUSERSITE", "PYTHONDONTWRITEBYTECODE", "PYTHONUTF8",
                   "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTHONIOENCODING", "LANG", "LC_ALL",
                   "HOME", "CODEX_HOME", "TMPDIR"}
        if type(override) is not dict or not set(override) <= allowed or any(
                type(v) is not str or "\0" in v for v in override.values()):
            raise ValueError("only explicit noncredential validation environment settings are allowed")
        environment = {"PATH": str(self.python_path.parent) + ":/usr/bin:/bin:/usr/sbin:/sbin",
                       "PYTHONPATH": str(self.workspace), "PYTHONNOUSERSITE": "1",
                       "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
                       "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "HOME": str(self.queue_root / "home"),
                       "TMPDIR": str(self.queue_root / "tmp")}
        environment.update(override)
        python_paths = environment["PYTHONPATH"].split(os.pathsep)
        if (not python_paths or python_paths[0] != str(self.workspace)
                or any(not Path(path).is_absolute() for path in python_paths)
                or any(environment[key] != "1" for key in ("PYTHONNOUSERSITE", "PYTHONDONTWRITEBYTECODE",
                                                           "PYTEST_DISABLE_PLUGIN_AUTOLOAD"))):
            raise ValueError("public validation environment protections cannot be weakened")
        return environment

    def _snapshot(self):
        value = self.snapshot_fn(self.workspace)
        if type(value) is not str or not _SHA.fullmatch(value):
            raise ValueError("snapshot callback must return an exact SHA-256")
        return value

    def _event(self, kind, **fields):
        self._sequence += 1
        document = {"schema": SCHEMA, "session_id": self.session_id, "sequence": self._sequence,
                    "kind": kind, "at_utc": _now(), "monotonic": time.monotonic(), **fields}
        path = self.evidence_root / "events" / f"{self._sequence:06d}.json"
        _write(path, _json(document))
        self._events.append({"path": str(path.relative_to(self.evidence_root)), "sha256": _sha(path.read_bytes())})
        return self._sequence

    def common_instructions(self):
        return common_instructions(self.python_path)

    def start(self):
        if self._started or self.evidence_root.exists() or self.queue_root.exists() or self.queue_root.is_symlink():
            raise ValueError("validation session paths must be new")
        self.entry_snapshot = self._snapshot()
        self.evidence_root.mkdir(parents=True, mode=0o700)
        for name in ("events", "scripts", "runs"):
            (self.evidence_root / name).mkdir(mode=0o700)
        self.queue_root.mkdir(mode=0o700)
        for name in ("checks", "requests", "responses", "tmp", "home", "anchors"):
            (self.queue_root / name).mkdir(mode=0o700)
        self._owner = _json({"schema": SCHEMA, "session_id": self.session_id, "role": self.role})
        _write(self.queue_root / "owner.json", self._owner, mode=0o444)
        _write(self.queue_root / "client.py", _CLIENT_SOURCE.encode(), mode=0o444)
        _write(self.evidence_root / "client-source.py", _CLIENT_SOURCE.encode())
        _write(self.evidence_root / "service-source.py", Path(__file__).read_bytes())
        self._queue_identity = (self.queue_root.stat().st_dev, self.queue_root.stat().st_ino)
        self._fds["workspace"] = os.open(self.workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self._fds["queue"] = os.open(self.queue_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for name in ("checks", "requests", "responses", "tmp", "home", "anchors"):
            self._fds[name] = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                     dir_fd=self._fds["queue"])
        self._directory_identities = {name: (os.fstat(fd).st_dev, os.fstat(fd).st_ino)
                                      for name, fd in self._fds.items() if name not in ("workspace", "queue")}
        self._started = True
        self._event("session_started", role=self.role, role_entry_snapshot=self.entry_snapshot,
                    python_path=str(self.python_path), sandbox_prefix=list(self.sandbox_prefix),
                    environment_keys=sorted(self._environment),
                    environment_sha256=_sha(_json(self._environment)))
        self._thread = threading.Thread(target=self._serve, name="trusted-validation-" + self.session_id,
                                        daemon=True)
        self._thread.start()
        return self

    def _helper_intact(self):
        root = self.queue_root.lstat()
        if not stat.S_ISDIR(root.st_mode) or (root.st_dev, root.st_ino) != self._queue_identity:
            return False
        for name, identity in self._directory_identities.items():
            info = os.stat(name, dir_fd=self._fds["queue"], follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != identity:
                return False
        return (_read_at(self._fds["queue"], "client.py", len(_CLIENT_SOURCE.encode()) + 1) == _CLIENT_SOURCE.encode()
                and _read_at(self._fds["queue"], "owner.json", 4096) == self._owner)

    def _serve(self):
        while not self._stop.is_set():
            try:
                names = sorted(name for name in os.listdir(self._fds["requests"]) if name.endswith(".json"))
                for name in names:
                    path = self.queue_root / "requests" / name
                    if self._stop.is_set():
                        break
                    if path.name in self._seen:
                        continue
                    self._seen.add(path.name)
                    self._handle(path)
            except Exception as exc:
                self._issues.append("service_failure:" + type(exc).__name__)
                self._stop.set()
            self._stop.wait(0.025)

    def _handle(self, path):
        response = {"ok": False, "status": "request_rejected", "request_id": path.stem}
        try:
            if not _REQUEST_ID.fullmatch(path.name) or not self._helper_intact():
                raise ValueError("helper or request identity differs")
            request = json.loads(_read_at(self._fds["requests"], path.name, MAX_REQUEST_BYTES))
            if type(request) is not dict or request.get("request_id") != path.stem or request.get("session_id") != self.session_id:
                raise ValueError("request does not belong to this session")
            operation = request.get("operation")
            fields = {"request_id", "session_id", "operation", "check_id"}
            if operation == "register":
                fields |= {"script", "expected", "mode"}
            if set(request) != fields or operation not in ("register", "run"):
                raise ValueError("only registration or execution requests are allowed")
            check_id = request["check_id"]
            if type(check_id) is not str or not _ID.fullmatch(check_id):
                raise ValueError("invalid check identity")
            if operation == "register":
                check = self._register(request)
            else:
                check = self._checks[check_id]
            response = {"ok": True, "request_id": path.stem, **self._execute(check)}
        except Exception as exc:
            self._issues.append("request_failure:" + type(exc).__name__)
            self._event("request_rejected", request_id=path.stem if _REQUEST_ID.fullmatch(path.name) else None,
                        error_type=type(exc).__name__)
        _write_at(self._fds["responses"], path.name, _json(response))

    def _register(self, request):
        check_id = request["check_id"]
        if check_id in self._checks or len(self._checks) >= MAX_CHECKS:
            raise ValueError("check identity is already frozen or check quota was reached")
        relative = request["script"]
        if type(relative) is not str or "\0" in relative or "\\" in relative:
            raise ValueError("ordinary relative public script required")
        path = PurePosixPath(relative)
        if path.is_absolute() or ".." in path.parts or not path.parts or (
                path.parts[0] == QUEUE_NAME and path.parts[:2] != (QUEUE_NAME, "checks")):
            raise ValueError("script is outside the public check surface")
        if _redact(relative, self.secret_filter) != relative:
            raise ValueError("secret-bearing script paths are not recorded")
        script = _read_beneath(self._fds["workspace"], path.parts, MAX_SCRIPT_BYTES)
        expected, mode = request["expected"], request["mode"]
        if type(expected) is not str or not expected.strip() or len(expected.encode()) > MAX_REQUEST_BYTES or mode not in ("python", "pytest"):
            raise ValueError("a bounded explicit expectation and supported mode are required")
        text = script.decode("utf-8")
        if _redact(text, self.secret_filter) != text or _redact(expected, self.secret_filter) != expected:
            raise ValueError("secret-bearing scripts or expectations are not executed")
        _write(self.evidence_root / "scripts" / f"{check_id}.py", script)
        _write(self.evidence_root / "scripts" / f"{check_id}.expected.txt", expected.encode())
        registration_snapshot = self._snapshot()
        sequence = self._event("check_registered", check_id=check_id, script_sha256=_sha(script),
                               expected_sha256=_sha(expected.encode()), mode=mode,
                               registration_snapshot=registration_snapshot)
        check = _Check(check_id, script, expected, mode, relative, _sha(script), _sha(expected.encode()),
                       sequence, registration_snapshot)
        self._checks[check_id] = check
        return check

    def _payload(self, check, ordinal):
        source = base64.b64encode(check.script).decode("ascii")
        name = str(self.workspace / check.source_path)
        if check.mode == "python":
            return ("import base64\n"
                    f"code = base64.b64decode({source!r})\n"
                    f"exec(compile(code, {name!r}, 'exec'), {{'__name__': '__main__', '__file__': {name!r}}})\n").encode()
        # The anchor is never imported: the collector executes the immutable
        # bytes embedded in this stdin bootstrap instead of rereading a file.
        anchor = self.queue_root / "anchors" / f"test_frozen_{ordinal:06d}.py"
        _write_at(self._fds["anchors"], anchor.name,
                  b"# Frozen collector anchor; source is supplied on stdin.\n", mode=0o444)
        return ("import base64, pathlib, types, pytest\n"
                f"source = base64.b64decode({source!r})\nanchor = pathlib.Path({str(anchor)!r})\n"
                "class FrozenModule(pytest.Module):\n"
                "    def _getobj(self):\n"
                "        module = types.ModuleType('lab_frozen_check')\n"
                f"        module.__file__ = {name!r}\n"
                f"        exec(compile(source, {name!r}, 'exec'), module.__dict__)\n"
                "        return module\n"
                "class FrozenPlugin:\n"
                "    @pytest.hookimpl(tryfirst=True)\n"
                "    def pytest_pycollect_makemodule(self, module_path, parent):\n"
                "        if pathlib.Path(module_path) == anchor:\n"
                "            return FrozenModule.from_parent(parent, path=module_path)\n"
                f"raise SystemExit(pytest.main(['-q', '-c', '/dev/null', '--rootdir', {str(self.workspace)!r}, "
                f"'--confcutdir', {str(self.workspace)!r}, '--noconftest', '-p', 'no:cacheprovider', str(anchor)], "
                "plugins=[FrozenPlugin()]))\n").encode()

    def _execute(self, check):
        if len(self._runs) >= MAX_RUNS:
            raise ValueError("validation run quota exceeded")
        ordinal = len(self._runs) + 1
        start_snapshot = self._snapshot()
        start_sequence = self._event("execution_started", check_id=check.check_id, run=ordinal,
                                     script_sha256=check.script_sha256,
                                     expected_sha256=check.expected_sha256, source_snapshot=start_snapshot)
        payload = self._payload(check, ordinal)
        result = self._spawn(payload)
        try:
            end_snapshot = self._snapshot()
        except Exception as exc:
            end_snapshot = None
            self._issues.append("run_snapshot_failure:" + type(exc).__name__)
        clean_outputs = {}
        output_records = {}
        base_capture_complete = result["streams_drained"] and not result["output_limit_exceeded"]
        capture_complete = base_capture_complete
        for stream in ("stdout", "stderr"):
            raw = result.pop(stream)
            observed = result[stream + "_observed_bytes"]
            saved = None
            stream_complete = base_capture_complete and observed == len(raw)
            capture_status = "complete" if stream_complete else "incomplete_stream_capture"
            redacted = False
            if stream_complete:
                try:
                    text = raw.decode("utf-8", errors="strict")
                    safe = _redact(text, self.secret_filter)
                    safe_raw = safe.encode()
                    if len(safe_raw) > self.output_limit_bytes:
                        raise ValueError("redacted output exceeds quota")
                    redacted = safe != text
                    saved = self.evidence_root / "runs" / f"{ordinal:06d}.{stream}.txt"
                    _write(saved, safe_raw)
                    clean_outputs[stream] = safe
                except Exception:
                    stream_complete = False
                    capture_status = "redaction_or_encoding_failure"
            capture_complete &= stream_complete
            output_records[stream] = {"observed_bytes": observed, "captured_bytes": len(raw),
                                      "observed_sha256": result[stream + "_sha256"],
                                      "complete": stream_complete, "redacted": redacted,
                                      "capture_status": capture_status,
                                      "path": str(saved.relative_to(self.evidence_root)) if saved else None,
                                      "saved_sha256": _sha(saved.read_bytes()) if saved else None}
        complete = (capture_complete and end_snapshot is not None and result["process_reaped"]
                    and result["process_group_absent"] and result["stop_reason"] is None)
        record = {"check_id": check.check_id, "run": ordinal, "mode": check.mode,
                  "script_sha256": check.script_sha256, "expected_sha256": check.expected_sha256,
                  "registration_sequence": check.registration_sequence, "start_sequence": start_sequence,
                  "source_start_sha256": start_snapshot, "source_end_sha256": end_snapshot,
                  "source_unchanged": start_snapshot == end_snapshot if end_snapshot is not None else None,
                  "role_entry_match": start_snapshot == self.entry_snapshot,
                  "first_run_phase": "before" if start_snapshot == self.entry_snapshot else "not_before",
                  "complete": complete, "outputs": output_records, **result}
        record["end_sequence"] = self._event("execution_finished", check_id=check.check_id, run=ordinal,
                                               exit_code=record["exit_code"], complete=complete,
                                               source_snapshot=end_snapshot)
        _write(self.evidence_root / "runs" / f"{ordinal:06d}.json", _json(record))
        self._runs.append(record)
        return {"status": "complete" if complete else "incomplete", "check_id": check.check_id,
                "run": ordinal, "exit_code": record["exit_code"], "complete": complete,
                "stdout": clean_outputs.get("stdout"), "stderr": clean_outputs.get("stderr"),
                "source_unchanged": record["source_unchanged"], "role_entry_match": record["role_entry_match"]}

    def _kill_active(self):
        with self._lock:
            process = self._active
            if process is not None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    # Preserve uncertainty about the group, but still close the
                    # exact child we own where the host allows that operation.
                    if process.poll() is None:
                        try:
                            process.kill()
                        except (ProcessLookupError, PermissionError):
                            pass

    def _spawn(self, payload):
        started = time.monotonic()
        arguments = (*self.sandbox_prefix, str(self.python_path), "-B", "-")
        process = subprocess.Popen(arguments, cwd=self.workspace, env=self._environment,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True)
        with self._lock:
            self._active = process
        buffers = {"stdout": bytearray(), "stderr": bytearray()}
        digests = {name: hashlib.sha256() for name in buffers}
        counts = {name: 0 for name in buffers}
        offset, stop, killed_at, drained = 0, None, None, False
        exit_code = None
        try:
            with selectors.DefaultSelector() as selector:
                for name in ("stdin", "stdout", "stderr"):
                    pipe = getattr(process, name)
                    os.set_blocking(pipe.fileno(), False)
                    selector.register(pipe, selectors.EVENT_WRITE if name == "stdin" else selectors.EVENT_READ, name)
                while selector.get_map():
                    elapsed = time.monotonic() - started
                    if stop is None and self._stop.is_set():
                        stop = "session_finalized"
                    if stop is None and elapsed >= self.check_timeout_seconds:
                        stop = "timeout"
                    if stop is not None or process.poll() is not None:
                        self._kill_active()
                        killed_at = killed_at or time.monotonic()
                    if killed_at is not None and time.monotonic() - killed_at > 3:
                        break
                    for key, _ in selector.select(0.025):
                        if key.data == "stdin":
                            try:
                                offset += os.write(key.fileobj.fileno(), payload[offset:offset + 65536])
                            except BlockingIOError:
                                continue
                            except BrokenPipeError:
                                if offset != len(payload):
                                    stop = stop or "stdin_incomplete"
                                offset = len(payload)
                            if offset == len(payload):
                                selector.unregister(key.fileobj)
                                key.fileobj.close()
                            continue
                        try:
                            chunk = os.read(key.fileobj.fileno(), 65536)
                        except BlockingIOError:
                            continue
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        counts[key.data] += len(chunk)
                        digests[key.data].update(chunk)
                        remaining = max(0, self.output_limit_bytes - sum(len(v) for v in buffers.values()))
                        buffers[key.data].extend(chunk[:remaining])
                        if sum(counts.values()) > self.output_limit_bytes:
                            stop = "output_limit"
                    if not selector.get_map():
                        drained = True
            try:
                exit_code = process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                stop = stop or "wait_unproven"
                self._kill_active()
        except Exception as exc:
            stop = stop or "capture_failure:" + type(exc).__name__
        finally:
            self._kill_active()
            try:
                if exit_code is None:
                    exit_code = process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            for name in ("stdin", "stdout", "stderr"):
                pipe = getattr(process, name)
                if pipe is not None and not pipe.closed:
                    pipe.close()
        absent = False
        until = time.monotonic() + 2
        while time.monotonic() < until:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                absent = True
                break
            except PermissionError:
                break
            time.sleep(0.025)
        with self._lock:
            self._active = None
        # Finalization can kill the child between the loop's cancellation check
        # and its last EOF read. Preserve that cancellation even when all pipes
        # drained before the next iteration would have observed the stop flag.
        if self._stop.is_set():
            stop = stop or "session_finalized"
        return {"process_pid": process.pid, "process_group_id": process.pid,
                "exit_code": exit_code, "stop_reason": stop, "started_monotonic": started,
                "ended_monotonic": time.monotonic(), "process_reaped": exit_code is not None,
                "process_group_absent": absent, "streams_drained": drained,
                "output_limit_exceeded": stop == "output_limit",
                **{name: bytes(value) for name, value in buffers.items()},
                **{name + "_observed_bytes": count for name, count in counts.items()},
                **{name + "_sha256": digest.hexdigest() for name, digest in digests.items()}}

    def finalize(self):
        if not self._started:
            raise ValueError("session was not started")
        if self._finalized:
            return self._final_result
        self._stop.set()
        self._kill_active()
        self._thread.join(timeout=10)
        if self._thread.is_alive():
            self._issues.append("service_thread_not_closed")
            raise RuntimeError("validation service did not close")
        try:
            final_snapshot = self._snapshot()
        except Exception as exc:
            final_snapshot = None
            self._issues.append("final_snapshot_failure:" + type(exc).__name__)
        try:
            if not self._helper_intact():
                self._issues.append("helper_integrity_changed")
        except Exception:
            self._issues.append("helper_integrity_unproven")
        pairs = []
        for check in self._checks.values():
            runs = [run for run in self._runs if run["check_id"] == check.check_id]
            before = [runs[0]] if runs and (runs[0]["complete"] and runs[0]["source_unchanged"]
                       and runs[0]["role_entry_match"] and check.registration_snapshot == self.entry_snapshot) else []
            after = [run for run in runs if run["complete"] and run["source_unchanged"]
                     and run["source_end_sha256"] == final_snapshot]
            pair = next(((left, right) for left in before for right in after
                         if left["run"] != right["run"] and left["end_sequence"] < right["start_sequence"]
                         and left["script_sha256"] == right["script_sha256"]
                         and left["expected_sha256"] == right["expected_sha256"]), None)
            pairs.append({"check_id": check.check_id, "status": "proven" if pair else "unknown",
                          "before_run": pair[0]["run"] if pair else None,
                          "after_run": pair[1]["run"] if pair else None,
                          "source_changed": self.entry_snapshot != final_snapshot if pair else None})
        pending = [name for name in os.listdir(self._fds["requests"])
                   if name.endswith(".json") and name not in self._seen]
        complete = bool(self._runs) and all(run["complete"] for run in self._runs) and not self._issues and not pending
        manifest = {"schema": SCHEMA, "scope": "registered_validation_only", "session_id": self.session_id,
                    "role": self.role, "status": "complete" if complete else "incomplete", "complete": complete,
                    "unmediated_execution_coverage": "unknown", "semantic_use_inferred": False,
                    "role_entry_snapshot": self.entry_snapshot, "role_final_snapshot": final_snapshot,
                    "client_source_sha256": _sha(_CLIENT_SOURCE.encode()),
                    "service_source_sha256": _sha((self.evidence_root / "service-source.py").read_bytes()),
                    "registered_secret_filter_available": self.secret_filter is not None,
                    "redaction_scope": "registered_values_and_common_credential_patterns",
                    "checks": [{"check_id": check.check_id, "mode": check.mode,
                                "source_path": check.source_path, "script_sha256": check.script_sha256,
                                "expected_sha256": check.expected_sha256,
                                "registration_sequence": check.registration_sequence,
                                "registration_snapshot": check.registration_snapshot,
                                "script_path": f"scripts/{check.check_id}.py",
                                "expected_path": f"scripts/{check.check_id}.expected.txt"}
                               for check in self._checks.values()],
                    "events": self._events, "runs": self._runs, "pairs": pairs,
                    "issues": self._issues, "unprocessed_requests": len(pending),
                    "limits": {"script_bytes": MAX_SCRIPT_BYTES, "output_bytes_per_check": self.output_limit_bytes,
                               "checks": MAX_CHECKS, "runs": MAX_RUNS}, "finalized_at_utc": _now()}
        path = self.evidence_root / "manifest.json"
        _write(path, _json(manifest))
        self._finalized = True
        self._final_result = {"manifest_path": str(path), "manifest_sha256": _sha(path.read_bytes()),
                              "status": manifest["status"], "complete": complete,
                              "summary": {"registered_checks": len(self._checks), "runs": len(self._runs),
                                          "proven_pairs": sum(p["status"] == "proven" for p in pairs),
                                          "unknown_pairs": sum(p["status"] == "unknown" for p in pairs)}}
        return self._final_result

    def cleanup_workspace(self):
        if not self._finalized or not self._helper_intact():
            raise ValueError("only this closed session's intact helper may be removed")
        shutil.rmtree(self.queue_root)
        for fd in self._fds.values():
            os.close(fd)
        self._fds = {}
        return {"removed": str(self.queue_root), "evidence_retained": str(self.evidence_root)}
