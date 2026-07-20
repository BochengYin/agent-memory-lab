"""macOS project OAuth backend using one bounded Security.framework helper."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import stat
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256,
    ProjectOAuthKeychainBackendFailed,
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainLocation,
    ProjectOAuthKeychainTransaction,
)
from agent_memory_lab.execution.bounded_secret_subprocess import (
    BoundedSecretSubprocessResult,
    run_bounded_secret_subprocess,
)

_HELPER_NAME = "agent-memory-lab-oauth-keychain"
_SAFE_ENVIRONMENT = {
    "LANG": "C",
    "LC_ALL": "C",
    "PATH": "/usr/bin:/bin",
}
_HELPER_TIMEOUT_SECONDS = 10.0
_HELPER_TERMINATION_TIMEOUT_SECONDS = 2.0
_NOT_FOUND_EXIT_CODE = 44
_MAXIMUM_HELPER_BYTES = 4 * 1024 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_LOCK_NAMES = {
    CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION: "claude-code.lock",
    CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION: "codex.lock",
}
_IDENTITY_FIELDS = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid")
PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_SHA256 = (
    "c84383f4779d0902621d332cd49d969d26736aedf26e1b54a2eadf641f107840"
)
PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID = (
    "agent-memory-lab.project-oauth-keychain-helper-source/v1"
)
_PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_PAYLOAD = {
    "binary_admission": {
        "content_sha256": "required_exact_runtime_pin",
        "execution_target": "revalidated_absolute_path",
        "maximum_bytes": _MAXIMUM_HELPER_BYTES,
        "mode": "0500",
        "no_follow": True,
        "opened_inode_revalidated": True,
        "owner": "current_euid",
        "parent_directory": {
            "identity_revalidated": True,
            "mode": "0700",
            "no_follow": True,
            "owner": "current_euid",
            "same_euid_processes_trusted": True,
        },
        "regular_file": True,
        "single_hard_link": True,
    },
    "contract_id": PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID,
    "helper_basename": _HELPER_NAME,
    "implementation": "Swift_Security.framework_generic_password",
    "items": (
        {
            "account": CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION.account,
            "provider": CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION.provider.value,
            "service": CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION.service,
        },
        {
            "account": CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION.account,
            "provider": CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION.provider.value,
            "service": CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION.service,
        },
    ),
    "operations": ("read", "create", "replace"),
    "process_contract": {
        "backend_failure_exit": 70,
        "duplicate_item_exit": 45,
        "invalid_request_exit": 64,
        "maximum_stdin_bytes": MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES,
        "maximum_stdout_bytes": MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES,
        "not_found_exit": _NOT_FOUND_EXIT_CODE,
        "secret_in_argv": False,
        "secret_in_environment": False,
        "secret_stderr": False,
        "write_secret_transport": "stdin",
        "read_secret_transport": "stdout",
    },
    "security_framework": {
        "authentication_ui": "fail",
        "item_class": "generic_password",
    },
    "source_path": "tools/project_oauth_keychain_helper/main.swift",
    "source_sha256": PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_SHA256,
    "state_contract_id": PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
    "state_contract_sha256": PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256,
}
PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_CANONICAL_JSON = json.dumps(
    _PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_PAYLOAD,
    allow_nan=False,
    sort_keys=True,
    separators=(",", ":"),
).encode("utf-8")
PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256 = hashlib.sha256(
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_CANONICAL_JSON
).hexdigest()

SecretCommandRunner = Callable[..., BoundedSecretSubprocessResult]


class MacOSProjectOAuthKeychainBackend:
    """Open exact project items under a process-wide provider lock."""

    def __init__(
        self,
        *,
        helper_executable: Path,
        helper_content_sha256: str,
        lock_root: Path,
        platform: str,
        command_runner: SecretCommandRunner = run_bounded_secret_subprocess,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            not isinstance(helper_executable, Path)
            or not helper_executable.is_absolute()
            or helper_executable.name != _HELPER_NAME
            or ".." in helper_executable.parts
            or "\x00" in str(helper_executable)
        ):
            raise ValueError("helper_executable must be the absolute project helper path")
        if (
            type(helper_content_sha256) is not str
            or _SHA256.fullmatch(helper_content_sha256) is None
        ):
            raise ValueError("helper_content_sha256 must be one lowercase SHA-256")
        if (
            not isinstance(lock_root, Path)
            or not lock_root.is_absolute()
            or ".." in lock_root.parts
            or "\x00" in str(lock_root)
        ):
            raise ValueError("lock_root must be one strict absolute path")
        if platform != "darwin":
            raise ValueError("project OAuth Keychain backend requires macOS")
        if not callable(command_runner):
            raise TypeError("command_runner must be callable")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        self._helper_executable = helper_executable
        self._helper_content_sha256 = helper_content_sha256
        self._lock_root = lock_root
        self._command_runner = command_runner
        self._monotonic_clock = monotonic_clock

    def open_exclusive(
        self,
        *,
        location: ProjectOAuthKeychainLocation,
    ) -> ProjectOAuthKeychainTransaction:
        if type(location) is not ProjectOAuthKeychainLocation or location not in _LOCK_NAMES:
            raise ProjectOAuthKeychainBackendFailed()
        _require_admitted_helper(
            path=self._helper_executable,
            expected_sha256=self._helper_content_sha256,
        )
        descriptor = _open_provider_lock(
            lock_root=self._lock_root,
            lock_name=_LOCK_NAMES[location],
        )
        return _MacOSProjectOAuthKeychainTransaction(
            descriptor=descriptor,
            helper_executable=self._helper_executable,
            helper_content_sha256=self._helper_content_sha256,
            location=location,
            command_runner=self._command_runner,
            monotonic_clock=self._monotonic_clock,
        )


class _MacOSProjectOAuthKeychainTransaction:
    def __init__(
        self,
        *,
        descriptor: int,
        helper_executable: Path,
        helper_content_sha256: str,
        location: ProjectOAuthKeychainLocation,
        command_runner: SecretCommandRunner,
        monotonic_clock: Callable[[], float],
    ) -> None:
        self._descriptor = descriptor
        self._helper_executable = helper_executable
        self._helper_content_sha256 = helper_content_sha256
        self._location = location
        self._command_runner = command_runner
        self._monotonic_clock = monotonic_clock
        self._closed = False

    def read(
        self,
        *,
        maximum_bytes: int,
        absolute_deadline_monotonic: float | None = None,
    ) -> bytearray | None:
        self._require_open()
        if (
            type(maximum_bytes) is not int
            or not 1 <= maximum_bytes <= MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES
        ):
            raise ProjectOAuthKeychainBackendFailed()
        result = self._invoke(
            operation="read",
            secret_stdin=None,
            absolute_deadline_monotonic=absolute_deadline_monotonic,
        )
        if result is None:
            return None
        if not 1 <= len(result) <= maximum_bytes:
            _clear(result)
            raise ProjectOAuthKeychainBackendFailed()
        return result

    def create(self, value: bytearray) -> None:
        self._require_open()
        self._write(operation="create", value=value)

    def replace(
        self,
        value: bytearray,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> None:
        self._require_open()
        self._write(
            operation="replace",
            value=value,
            absolute_deadline_monotonic=absolute_deadline_monotonic,
        )

    def close(self) -> None:
        """Prove unlock without ever raising after the lock has been released."""

        if self._closed:
            return
        try:
            fcntl.flock(self._descriptor, fcntl.LOCK_UN)
        except OSError:
            raise ProjectOAuthKeychainBackendFailed() from None
        self._closed = True
        with suppress(OSError):
            os.close(self._descriptor)

    def _write(
        self,
        *,
        operation: str,
        value: bytearray,
        absolute_deadline_monotonic: float | None = None,
    ) -> None:
        if (
            type(value) is not bytearray
            or not 1 <= len(value) <= MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES
        ):
            raise ProjectOAuthKeychainBackendFailed()
        result = self._invoke(
            operation=operation,
            secret_stdin=value,
            absolute_deadline_monotonic=absolute_deadline_monotonic,
        )
        if result is not None:
            _clear(result)
            raise ProjectOAuthKeychainBackendFailed()

    def _invoke(
        self,
        *,
        operation: str,
        secret_stdin: bytearray | None,
        absolute_deadline_monotonic: float | None = None,
    ) -> bytearray | None:
        if operation not in {"read", "create", "replace"}:
            raise ProjectOAuthKeychainBackendFailed()
        _require_admitted_helper(
            path=self._helper_executable,
            expected_sha256=self._helper_content_sha256,
        )
        helper_timeout_seconds = _HELPER_TIMEOUT_SECONDS
        helper_work_deadline_monotonic = None
        if absolute_deadline_monotonic is not None:
            parent_deadline = _require_absolute_deadline(absolute_deadline_monotonic)
            helper_work_deadline_monotonic = parent_deadline - _HELPER_TERMINATION_TIMEOUT_SECONDS
            helper_remaining = helper_work_deadline_monotonic - self._read_monotonic_clock()
            if helper_remaining <= 0:
                raise ProjectOAuthKeychainBackendFailed()
            helper_timeout_seconds = min(
                _HELPER_TIMEOUT_SECONDS,
                helper_remaining,
            )
        capture = None
        stdout = None
        try:
            capture = self._command_runner(
                (
                    str(self._helper_executable),
                    operation,
                    self._location.service,
                    self._location.account,
                ),
                timeout_seconds=helper_timeout_seconds,
                absolute_deadline_monotonic=helper_work_deadline_monotonic,
                termination_timeout_seconds=_HELPER_TERMINATION_TIMEOUT_SECONDS,
                output_limit_bytes=MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES,
                environment=dict(_SAFE_ENVIRONMENT),
                secret_stdin=secret_stdin,
                input_limit_bytes=(
                    MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES if secret_stdin is not None else None
                ),
            )
            if type(capture) is not BoundedSecretSubprocessResult or not capture.lifecycle_proven:
                raise ValueError
            if capture.stderr:
                raise ValueError
            if (
                absolute_deadline_monotonic is not None
                and self._read_monotonic_clock() >= absolute_deadline_monotonic
            ):
                raise TimeoutError
            if operation == "read":
                if capture.returncode == _NOT_FOUND_EXIT_CODE and not capture.stdout:
                    return None
                if capture.returncode != 0 or not capture.stdout:
                    raise ValueError
                stdout = capture.take_stdout()
                return stdout
            if capture.returncode != 0 or capture.stdout:
                raise ValueError
            return None
        except BaseException:
            if stdout is not None:
                _clear(stdout)
            raise ProjectOAuthKeychainBackendFailed() from None
        finally:
            if capture is not None:
                capture.clear()

    def _require_open(self) -> None:
        if self._closed:
            raise ProjectOAuthKeychainBackendFailed()

    def _read_monotonic_clock(self) -> float:
        value = self._monotonic_clock()
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ProjectOAuthKeychainBackendFailed()
        return float(value)


def _require_absolute_deadline(value: float) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ProjectOAuthKeychainBackendFailed()
    return float(value)


def _open_provider_lock(*, lock_root: Path, lock_name: str) -> int:
    root_descriptor = None
    descriptor = None
    try:
        _prepare_lock_root(lock_root)
        before = os.lstat(lock_root)
        if (
            stat.S_ISLNK(before.st_mode)
            or not stat.S_ISDIR(before.st_mode)
            or before.st_uid != os.geteuid()
            or stat.S_IMODE(before.st_mode) != 0o700
        ):
            raise ValueError
        root_descriptor = os.open(
            lock_root,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
        )
        opened = os.fstat(root_descriptor)
        after = os.lstat(lock_root)
        if any(
            getattr(before, field) != getattr(opened, field)
            or getattr(before, field) != getattr(after, field)
            for field in _IDENTITY_FIELDS
        ):
            raise ValueError
        descriptor = os.open(
            lock_name,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=root_descriptor,
        )
        lock_stat = os.fstat(descriptor)
        path_stat = os.stat(lock_name, dir_fd=root_descriptor, follow_symlinks=False)
        if (
            not stat.S_ISREG(lock_stat.st_mode)
            or lock_stat.st_uid != os.geteuid()
            or stat.S_IMODE(lock_stat.st_mode) != 0o600
            or lock_stat.st_nlink != 1
            or any(
                getattr(lock_stat, field) != getattr(path_stat, field) for field in _IDENTITY_FIELDS
            )
        ):
            raise ValueError
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProjectOAuthKeychainLeaseBusy() from None
        result = descriptor
        descriptor = None
        return result
    except ProjectOAuthKeychainLeaseBusy:
        raise
    except BaseException:
        raise ProjectOAuthKeychainBackendFailed() from None
    finally:
        if descriptor is not None:
            with suppress(OSError):
                os.close(descriptor)
        if root_descriptor is not None:
            with suppress(OSError):
                os.close(root_descriptor)


def _prepare_lock_root(lock_root: Path) -> None:
    parent_descriptor = None
    try:
        parent = lock_root.parent
        if parent == lock_root or not lock_root.name:
            raise ValueError
        before = os.lstat(parent)
        if (
            stat.S_ISLNK(before.st_mode)
            or not stat.S_ISDIR(before.st_mode)
            or before.st_uid != os.geteuid()
            or stat.S_IMODE(before.st_mode) != 0o700
        ):
            raise ValueError
        parent_descriptor = os.open(
            parent,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
        )
        opened = os.fstat(parent_descriptor)
        after = os.lstat(parent)
        if any(
            getattr(before, field) != getattr(opened, field)
            or getattr(before, field) != getattr(after, field)
            for field in _IDENTITY_FIELDS
        ):
            raise ValueError
        with suppress(FileExistsError):
            os.mkdir(lock_root.name, mode=0o700, dir_fd=parent_descriptor)
        created = os.stat(
            lock_root.name,
            dir_fd=parent_descriptor,
            follow_symlinks=False,
        )
        if (
            not stat.S_ISDIR(created.st_mode)
            or created.st_uid != os.geteuid()
            or stat.S_IMODE(created.st_mode) != 0o700
        ):
            raise ValueError
    except BaseException:
        raise ProjectOAuthKeychainBackendFailed() from None
    finally:
        if parent_descriptor is not None:
            with suppress(OSError):
                os.close(parent_descriptor)


def _require_admitted_helper(*, path: Path, expected_sha256: str) -> None:
    descriptor = None
    parent_descriptor = None
    try:
        parent = path.parent
        parent_before = os.lstat(parent)
        if (
            stat.S_ISLNK(parent_before.st_mode)
            or not stat.S_ISDIR(parent_before.st_mode)
            or parent_before.st_uid != os.geteuid()
            or stat.S_IMODE(parent_before.st_mode) != 0o700
        ):
            raise ValueError
        parent_descriptor = os.open(
            parent,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
        )
        parent_opened = os.fstat(parent_descriptor)
        parent_after = os.lstat(parent)
        if any(
            getattr(parent_before, field) != getattr(parent_opened, field)
            or getattr(parent_before, field) != getattr(parent_after, field)
            for field in _IDENTITY_FIELDS
        ):
            raise ValueError
        before = os.lstat(path)
        if (
            stat.S_ISLNK(before.st_mode)
            or not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or stat.S_IMODE(before.st_mode) != 0o500
            or before.st_nlink != 1
            or not 1 <= before.st_size <= _MAXIMUM_HELPER_BYTES
        ):
            raise ValueError
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        opened = os.fstat(descriptor)
        after = os.lstat(path)
        fields = (
            "st_dev",
            "st_ino",
            "st_mode",
            "st_uid",
            "st_gid",
            "st_nlink",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if any(
            getattr(before, field) != getattr(opened, field)
            or getattr(before, field) != getattr(after, field)
            for field in fields
        ):
            raise ValueError
        digest = hashlib.sha256()
        observed = 0
        while True:
            chunk = os.read(descriptor, min(64 * 1024, _MAXIMUM_HELPER_BYTES + 1 - observed))
            if not chunk:
                break
            digest.update(chunk)
            observed += len(chunk)
            if observed > _MAXIMUM_HELPER_BYTES:
                raise ValueError
        after_read = os.fstat(descriptor)
        after_path = os.lstat(path)
        parent_after_read = os.lstat(parent)
        if (
            observed != before.st_size
            or digest.hexdigest() != expected_sha256
            or any(
                getattr(opened, field) != getattr(after_read, field)
                or getattr(opened, field) != getattr(after_path, field)
                for field in fields
            )
            or any(
                getattr(parent_opened, field) != getattr(parent_after_read, field)
                for field in _IDENTITY_FIELDS
            )
        ):
            raise ValueError
    except BaseException:
        raise ProjectOAuthKeychainBackendFailed() from None
    finally:
        if descriptor is not None:
            with suppress(OSError):
                os.close(descriptor)
        if parent_descriptor is not None:
            with suppress(OSError):
                os.close(parent_descriptor)


def _clear(value: bytearray) -> None:
    for index in range(len(value)):
        value[index] = 0
    value.clear()
