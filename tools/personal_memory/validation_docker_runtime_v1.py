"""Host-owned execution of one registered public check in a pinned local image."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time
from types import FunctionType, SimpleNamespace
from uuid import uuid4

from .validation_evidence_v2 import QUEUE_NAME, ValidationSession, snapshot_workspace


SCHEMA = "personal-memory/registered-public-docker-runtime/v1"
WORKTREE = PurePosixPath("/workspace")
OWNER_LABEL = "agent-memory-lab.public-validation-owner"
_SHA = re.compile(r"[0-9a-f]{64}")
_IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
_SIZE = re.compile(r"[1-9][0-9]{0,4}[mk]")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_SKIP = {"__pycache__", ".pytest_cache", ".git"}
_FORBIDDEN = {QUEUE_NAME, ".ssh", ".aws", ".gnupg", ".codex", ".claude", ".docker",
              ".netrc", ".env", "credentials.json"}
_MAX_BYTES = 512 * 1024 * 1024
_MAX_ENTRIES = 200_000
_INSPECT = ('[{{json .Id}},{{json .Name}},{{json .Image}},'
            '{{json (index .Config.Labels "' + OWNER_LABEL + '")}},'
            '{{json .State.Status}},{{json .State.ExitCode}},{{json .State.OOMKilled}},'
            '{{json .State.Error}},{{json .State.StartedAt}},{{json .State.FinishedAt}}]')
_ENV = {
    "HOME": "/tmp", "TMPDIR": "/tmp", "PYTHONNOUSERSITE": "1",
    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
    "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
}


def _ordinary_absolute(value):
    if type(value) is not str:
        raise ValueError("exact absolute runtime path required")
    path = PurePosixPath(value)
    if not path.is_absolute() or str(path) != value or ".." in path.parts or any(c in value for c in ",\0\r\n"):
        raise ValueError("ordinary absolute runtime path required")
    return path


def _logical_relative(value):
    if type(value) is not str:
        raise ValueError("ordinary relative worktree path required")
    path = PurePosixPath(value)
    if path.is_absolute() or str(path) != value or ".." in path.parts or "\\" in value or "\0" in value:
        raise ValueError("ordinary relative worktree path required")
    return path


@dataclass(frozen=True)
class PublicDockerRuntime:
    """Host-frozen values supplied only after the actual public route is qualified."""

    docker_executable: str
    docker_executable_sha256: str
    local_socket_path: str
    image_content_id: str
    platform: str
    interpreter: str
    python_version: str
    public_calibration_sha256: str
    memory: str
    pids_limit: int
    tmpfs_size: str
    python_root: str = "."

    def __post_init__(self):
        for value in (self.docker_executable, self.local_socket_path, self.interpreter):
            if _ordinary_absolute(value) == PurePosixPath("/"):
                raise ValueError("runtime path must identify a file")
        for value in (self.docker_executable_sha256, self.public_calibration_sha256):
            if type(value) is not str or not _SHA.fullmatch(value):
                raise ValueError("an exact qualified runtime commitment is required")
        if (type(self.image_content_id) is not str or not _IMAGE.fullmatch(self.image_content_id)
                or self.platform not in {"linux/arm64", "linux/amd64"}
                or type(self.python_version) is not str or not _VERSION.fullmatch(self.python_version)):
            raise ValueError("an actual qualified image, platform and Python are required")
        if (type(self.memory) is not str or not _SIZE.fullmatch(self.memory)
                or type(self.tmpfs_size) is not str or not _SIZE.fullmatch(self.tmpfs_size)
                or type(self.pids_limit) is not int or not 1 <= self.pids_limit <= 4096):
            raise ValueError("explicit finite container resources are required")
        root = _logical_relative(self.python_root)
        if set(root.parts) & (_SKIP | _FORBIDDEN):
            raise ValueError("the Python import root must be public")

    def verify_local_client(self):
        executable = Path(self.docker_executable)
        socket = Path(self.local_socket_path)
        if (executable.resolve(strict=True) != executable or not executable.is_file()
                or socket.resolve(strict=True) != socket or not socket.is_socket()):
            raise ValueError("runtime requires the exact local client and Unix socket")
        with executable.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != self.docker_executable_sha256:
                raise ValueError("local runtime client identity changed")

    def commitment(self):
        return {"schema": SCHEMA, **asdict(self), "network": "none", "mount_mode": "read_only_public_stage",
                "container_uid_gid": "65534:65534", "cli_environment_inherited": False}


@dataclass(frozen=True)
class DockerPayload:
    stdin: bytes
    source_path: PurePosixPath
    script: bytes
    anchor: tuple[str, bytes] | None


def public_payload(check, ordinal):
    """Reuse the V2 immutable bootstrap against explicit container paths."""
    relative = PurePosixPath(check.source_path)
    if (relative.is_absolute() or not relative.parts or ".." in relative.parts
            or (QUEUE_NAME in relative.parts and relative.parts[:2] != (QUEUE_NAME, "checks"))):
        raise ValueError("unsupported logical checker location")
    marker, saved = object(), []

    def anchor_only(fd, name, data, *, mode):
        if (fd is not marker or name != f"test_frozen_{ordinal:06d}.py" or mode != 0o444 or saved):
            raise ValueError("unexpected frozen pytest anchor")
        saved.append((name, data))

    original = ValidationSession._payload
    mapped = FunctionType(original.__code__, {**original.__globals__, "_write_at": anchor_only})
    view = SimpleNamespace(workspace=WORKTREE, queue_root=WORKTREE / QUEUE_NAME, _fds={"anchors": marker})
    body = mapped(view, check, ordinal)
    if bool(saved) != (check.mode == "pytest"):
        raise ValueError("checker mode does not bind its expected anchor")
    return DockerPayload(body, relative, check.script, saved[0] if saved else None)


def _stage_public_tree(session, target, payload, expected, check_open):
    target.mkdir(mode=0o755)
    target.chmod(0o755)
    workspace_fd = session._fds["workspace"]
    current = session.workspace.lstat()
    original = os.fstat(workspace_fd)
    if (current.st_dev, current.st_ino) != (original.st_dev, original.st_ino):
        raise ValueError("public workspace identity changed")
    links, entries, size = [], 0, 0
    for parent, directories, files, fd in os.fwalk(".", dir_fd=workspace_fd, follow_symlinks=False):
        check_open()
        parent = Path(parent)
        excluded = _SKIP | ({QUEUE_NAME} if parent == Path(".") else set())
        directories[:] = sorted(name for name in directories if name not in excluded)
        for name in sorted([*directories, *(x for x in files if x not in excluded)]):
            check_open()
            if name in _FORBIDDEN:
                raise ValueError("non-public leaf in staged worktree")
            entries += 1
            if entries > _MAX_ENTRIES:
                raise ValueError("public worktree entry quota")
            path = target / parent / name
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                path.mkdir(mode=0o755)
                path.chmod(0o755)
            elif stat.S_ISLNK(info.st_mode):
                value = os.readlink(name, dir_fd=fd)
                if Path(value).is_absolute():
                    raise ValueError("absolute source link")
                path.symlink_to(value)
                links.append(path)
            elif stat.S_ISREG(info.st_mode):
                source_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(source_fd, "rb") as source, path.open("xb") as destination:
                    bound = os.fstat(source.fileno())
                    if (not stat.S_ISREG(bound.st_mode) or bound.st_nlink != 1
                            or (bound.st_dev, bound.st_ino) != (info.st_dev, info.st_ino)):
                        raise ValueError("public source identity changed during staging")
                    while data := source.read(1024 * 1024):
                        check_open()
                        size += len(data)
                        if size > _MAX_BYTES:
                            raise ValueError("public worktree byte quota")
                        destination.write(data)
                path.chmod(0o444 | (info.st_mode & 0o111))
            else:
                raise ValueError("special source entry")
    if any(not path.resolve().is_relative_to(target) for path in links):
        raise ValueError("source link leaves staged worktree")
    if snapshot_workspace(target) != expected:
        raise ValueError("staged tree differs from recorded start snapshot")
    check_open()
    if payload.anchor or payload.source_path.parts[0] == QUEUE_NAME:
        queue = target / QUEUE_NAME
        queue.mkdir()
        queue.chmod(0o755)
    if payload.source_path.parts[0] == QUEUE_NAME:
        script = target.joinpath(*payload.source_path.parts)
        parent = target / QUEUE_NAME
        for component in payload.source_path.parts[1:-1]:
            parent /= component
            parent.mkdir()
            parent.chmod(0o755)
        script.write_bytes(payload.script)
        script.chmod(0o444)
    if payload.anchor:
        anchor_folder = target / QUEUE_NAME / "anchors"
        anchor_folder.mkdir()
        anchor_folder.chmod(0o755)
        name, value = payload.anchor
        (anchor_folder / name).write_bytes(value)
        (anchor_folder / name).chmod(0o444)


class _CaptureView:
    """Expose only the original host capture state, with the remaining deadline."""

    def __init__(self, session, seconds, terminate_container):
        self.session = session
        self.check_timeout_seconds = seconds
        self.terminate_container = terminate_container
        self.termination_requested = False

    def __getattr__(self, key):
        return getattr(self.session, key)

    @property
    def _active(self):
        return self.session._active

    @_active.setter
    def _active(self, value):
        self.session._active = value

    def _kill_active(self):
        process = self._active
        live = process is not None and process.poll() is None
        self.session._kill_active()
        if not self.termination_requested and (live or self.session._stop.is_set()):
            self.termination_requested = True
            self.terminate_container()


class _OwnedContainer:
    def __init__(self, runtime, root, session_id):
        self.runtime, self.root = runtime, root
        self.owner = f"{session_id}-{uuid4().hex}"
        self.name = "aml-public-check-" + self.owner
        self.docker = (runtime.docker_executable, "--host", "unix://" + runtime.local_socket_path,
                       "--config", str(root / "empty-cli-home"))
        self.env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(root / "empty-cli-home")}
        self.attempted = self.uncertain_create = False
        self.container_id = None
        self.control = {}

    def call(self, key, args, deadline):
        remaining = min(2.5, deadline - time.monotonic())
        if remaining <= 0:
            self.control[key] = {"os_exit": None, "status": "deadline"}
            return None
        try:
            result = subprocess.run((*self.docker, *args), cwd=self.root, env=self.env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=remaining, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.control[key] = {"os_exit": None, "status": type(exc).__name__}
            return None
        self.control[key] = {"os_exit": result.returncode, "status": "waited"}
        return result.stdout if result.returncode == 0 and len(result.stdout) <= 4096 else None

    def inspect(self, key, identity, deadline):
        raw = self.call(key, ("container", "inspect", "--format", _INSPECT, identity), deadline)
        try:
            fields = json.loads(raw) if raw is not None else None
        except (ValueError, UnicodeError):
            return None
        if (type(fields) is list and len(fields) == 10 and type(fields[0]) is str and _SHA.fullmatch(fields[0])
                and fields[1:4] == ["/" + self.name, self.runtime.image_content_id, self.owner]
                and identity in (self.name, fields[0])):
            return fields
        return None

    def create(self, tree, deadline):
        runtime = self.runtime
        descriptor = self.call("image", ("image", "inspect", "--format", '{{.Id}} {{.Os}}/{{.Architecture}} {{json .Config.Volumes}}',
                                         runtime.image_content_id), deadline)
        fields = descriptor.split() if descriptor is not None else []
        if fields[:2] != [runtime.image_content_id.encode(), runtime.platform.encode()] or fields[2:] not in ([b"null"], [b"{}"]):
            raise ValueError("the exact local image, platform or no-volume policy differs")
        if "," in str(tree):
            raise ValueError("worktree mount syntax is ambiguous")
        python_root = tree.joinpath(*PurePosixPath(runtime.python_root).parts)
        if not python_root.is_dir() or not python_root.resolve().is_relative_to(tree):
            raise ValueError("staged public import root is absent")
        environment = {**_ENV, "PYTHONPATH": str(WORKTREE / runtime.python_root)}
        args = ("container", "create", "--name", self.name, "--label", f"{OWNER_LABEL}={self.owner}",
                "--pull=never", "--platform", runtime.platform, "--network=none", "--read-only",
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", "65534:65534",
                "--pids-limit", str(runtime.pids_limit), "--memory", runtime.memory,
                "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,mode=1777,size={runtime.tmpfs_size}",
                "--mount", f"type=bind,src={tree},dst={WORKTREE},readonly",
                "--workdir", str(WORKTREE), "--interactive",
                *(item for k, v in environment.items() for item in ("--env", f"{k}={v}")),
                "--entrypoint", runtime.interpreter, runtime.image_content_id, "-B", "-")
        self.create_argv_sha256 = sha256(json.dumps(args).encode()).hexdigest()
        self.attempted = True
        output = self.call("create", args, deadline)
        self.uncertain_create = self.control["create"]["os_exit"] is None
        state = self.inspect("created_identity", self.name, deadline)
        if state is not None:
            self.container_id = state[0]
        if state is None or output is None or output.strip() != self.container_id.encode() or state[4] != "created":
            raise ValueError("no exact normal owned container creation")

    def capture(self, session, payload, remaining):
        original = ValidationSession._spawn
        expected = (*session.sandbox_prefix, str(session.python_path), "-B", "-")

        def attached(arguments, **kwargs):
            if tuple(arguments) != expected or set(kwargs) != {"cwd", "env", "stdin", "stdout", "stderr", "start_new_session"}:
                raise ValueError("original capture call shape differs")
            if any(kwargs[key] != subprocess.PIPE for key in ("stdin", "stdout", "stderr")) or kwargs["start_new_session"] is not True:
                raise ValueError("original capture protections differ")
            return subprocess.Popen((*self.docker, "container", "start", "--attach", "--interactive", self.container_id),
                                    cwd=self.root, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, start_new_session=True)

        subprocess_view = SimpleNamespace(Popen=attached, PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired)
        read = FunctionType(original.__code__, {**original.__globals__, "subprocess": subprocess_view})
        def cancel_owned():
            self.call("terminate_owned", ("container", "kill", self.container_id), time.monotonic() + 2)

        return read(_CaptureView(session, remaining, cancel_owned), payload)

    def payload_exit(self, deadline):
        waited = self.call("payload_wait", ("container", "wait", self.container_id), deadline)
        if waited is None:
            return None
        state = self.inspect("exited_state", self.container_id, deadline)
        if (state is None or state[4] != "exited" or type(state[5]) is not int or not 0 <= state[5] <= 255
                or state[6] is not False or state[7] != ""
                or any(type(stamp) is not str or stamp.startswith("0001-") or not stamp for stamp in state[8:])):
            return None
        if waited.strip() != str(state[5]).encode():
            return None
        return state[5]

    def close(self):
        if not self.attempted:
            return True
        deadline = time.monotonic() + 4
        if self.container_id is None:
            observed = self.inspect("recover_owned_identity", self.name, deadline)
            if observed is not None:
                self.container_id = observed[0]
        if self.container_id is not None:
            self.call("remove_owned", ("container", "rm", "--force", "--volumes", self.container_id), deadline)
        def absent(key, filter_):
            matching = self.call(key, ("container", "ls", "--all", "--no-trunc", "--filter", filter_,
                                       "--format", "{{.ID}}"), deadline)
            return matching is not None and matching.strip() == b""

        absent_name = absent("owned_name_absence", f"name=^/{self.name}$")
        absent_id = self.container_id is None or absent("owned_id_absence", f"id={self.container_id}")
        # An interrupted create can still be in progress server-side. Do not
        # treat a presently empty query as an acknowledgement of that create.
        return absent_name and absent_id and (not self.uncertain_create or self.container_id is not None)


def _empty_capture(started):
    record = {"process_pid": None, "process_group_id": None, "exit_code": None,
              "process_reaped": False, "process_group_absent": False,
              "streams_drained": False, "output_limit_exceeded": False,
              "started_monotonic": started, "ended_monotonic": started, "stop_reason": None}
    for stream in ("stdout", "stderr"):
        record.update({stream: b"", stream + "_observed_bytes": 0, stream + "_sha256": sha256(b"").hexdigest()})
    return record


def run_registered_docker_check(session, runtime, payload, source_start):
    """Return the original capture fields with distinct host and engine facts."""
    started = time.monotonic()
    deadline = started + session.check_timeout_seconds
    result, lease, stage_root = _empty_capture(started), None, None
    payload_exit, cleaned, staged, live_matched = None, True, False, False
    phase = "stage"

    def open_check():
        if session._stop.is_set():
            raise InterruptedError("validation session closed")
        if time.monotonic() >= deadline:
            raise TimeoutError("validation deadline reached")

    try:
        open_check()
        session.temp_context.verify()
        # The role may write its native temp scratch. A bind source and the
        # local CLI config must instead stay in the disjoint trusted journal.
        stage_root = Path(tempfile.mkdtemp(prefix=".public-docker-check-", dir=session.evidence_root))
        (stage_root / "empty-cli-home").mkdir(mode=0o700)
        tree = stage_root / "workspace"
        _stage_public_tree(session, tree, payload, source_start, open_check)
        staged = True
        if session.snapshot_fn(session.workspace) != source_start:
            raise ValueError("live source changed during staging")
        live_matched = True
        lease = _OwnedContainer(runtime, stage_root, session.session_id)
        phase = "create"
        open_check()
        lease.create(tree, deadline)
        phase = "attach"
        open_check()
        # Exit 86 is kept unavailable to scientific scoring when the Python
        # identity check fails. The registered bootstrap is otherwise unchanged.
        prefix = ("import os as _aml_os, sys as _aml_sys\n"
                  f"if _aml_os.path.realpath(_aml_sys.executable) != {runtime.interpreter!r}"
                  f" or '.'.join(map(str, _aml_sys.version_info[:3])) != {runtime.python_version!r}:\n"
                  "    raise SystemExit(86)\n"
                  "del _aml_os, _aml_sys\n").encode()
        open_check()
        result = lease.capture(session, prefix + payload.stdin, deadline - time.monotonic())
        phase = "payload_wait"
        if result["stop_reason"] is None:
            open_check()
            payload_exit = lease.payload_exit(deadline)
            if payload_exit is None or result["exit_code"] not in (0, payload_exit):
                result["stop_reason"] = "docker_payload_exit_unproven"
            elif payload_exit == 86:
                result["stop_reason"] = "docker_runtime_or_reserved_exit"
    except Exception as exc:
        result["stop_reason"] = f"docker_{phase}:{type(exc).__name__}"
    finally:
        if lease is not None:
            cleaned = lease.close()
        if stage_root is not None and cleaned:
            try:
                shutil.rmtree(stage_root)
                cleaned = not os.path.lexists(stage_root)
            except OSError:
                cleaned = False
        if not cleaned:
            result["stop_reason"] = result["stop_reason"] or "docker_owned_cleanup_unproven"
    host_exit = result["exit_code"]
    attach_started = result["started_monotonic"] if result["process_pid"] is not None else None
    if session._stop.is_set():
        result["stop_reason"] = result["stop_reason"] or "session_finalized"
    result["exit_code"] = payload_exit
    result["started_monotonic"] = started
    result["ended_monotonic"] = time.monotonic()
    result["docker_runtime"] = {
        "schema": SCHEMA, "image_content_id": runtime.image_content_id,
        "runtime_commitment_sha256": sha256(json.dumps(runtime.commitment(), sort_keys=True).encode()).hexdigest(),
        "source_snapshot_staged": source_start if staged else None,
        "source_snapshot_admitted": source_start if live_matched else None,
        "host_attach_os_exit": host_exit, "container_payload_exit": payload_exit,
        "host_attach_capture_started_monotonic": attach_started,
        "container_name": lease.name if lease else None, "container_id": lease.container_id if lease else None,
        "create_argv_sha256": getattr(lease, "create_argv_sha256", None),
        "owned_cleanup_confirmed": cleaned, "quarantined_stage": str(stage_root) if not cleaned and stage_root else None,
        "container_creation_attempted": lease.attempted if lease else False,
        "control_waits": lease.control if lease else {},
    }
    return result
