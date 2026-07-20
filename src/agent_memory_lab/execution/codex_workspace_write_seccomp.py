"""Hash-pinned Docker seccomp profile for the Codex workspace-write sandbox."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID = "codex-workspace-write-minimal-seccomp-v1"
CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256 = (
    "fd92c7b02d40c3a0d813df4ec69e4142cd411692050377f052ce84192a830b50"
)
CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT = (
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256,
)
# Provenance: unmodified Docker Engine 28.5.2 default seccomp profile bytes.
DOCKER_28_5_2_DEFAULT_SECCOMP_SOURCE_SHA256 = (
    "01536f1d1df938ae611eba20d6349e0de7a99b6ecdee1549427a0b01b8301e28"
)

_MAX_PROFILE_BYTES = 32 * 1024
_PACKAGED_PROFILE_PATH = (
    Path(__file__).with_name("seccomp_profiles") / "codex_workspace_write_minimal_v1.json"
)


class CodexWorkspaceWriteSeccompError(RuntimeError):
    """The exact repo-owned seccomp profile could not be verified."""


def _read_verified_profile(
    profile_path: Path | None = None,
) -> tuple[Path, bytes]:
    """Read the exact approved bytes through one no-follow descriptor."""

    absolute_path = Path(
        os.path.abspath(profile_path if profile_path is not None else _PACKAGED_PROFILE_PATH)
    )
    try:
        path_status = absolute_path.lstat()
    except OSError as error:
        raise CodexWorkspaceWriteSeccompError(
            "Codex workspace-write seccomp profile is unavailable"
        ) from error
    if not stat.S_ISREG(path_status.st_mode):
        raise CodexWorkspaceWriteSeccompError(
            "Codex workspace-write seccomp profile must be a regular non-symlink file"
        )
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(absolute_path, flags)
        with os.fdopen(descriptor, "rb") as source:
            opened_status = os.fstat(source.fileno())
            if not stat.S_ISREG(opened_status.st_mode) or (
                opened_status.st_dev,
                opened_status.st_ino,
            ) != (path_status.st_dev, path_status.st_ino):
                raise CodexWorkspaceWriteSeccompError(
                    "Codex workspace-write seccomp profile must be a regular non-symlink file"
                )
            content = source.read(_MAX_PROFILE_BYTES + 1)
    except OSError as error:
        raise CodexWorkspaceWriteSeccompError(
            "Codex workspace-write seccomp profile is unavailable"
        ) from error
    if len(content) > _MAX_PROFILE_BYTES:
        raise CodexWorkspaceWriteSeccompError(
            "Codex workspace-write seccomp profile exceeds the size limit"
        )
    if hashlib.sha256(content).hexdigest() != CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256:
        raise CodexWorkspaceWriteSeccompError(
            "Codex workspace-write seccomp profile hash differs from the contract"
        )
    return absolute_path, content


def codex_workspace_write_seccomp_security_opt(
    profile_path: Path | None = None,
) -> str:
    """Verify the packaged source and return its path for read-only inspection."""

    absolute_path, _ = _read_verified_profile(profile_path)
    return f"seccomp={absolute_path}"


def codex_workspace_write_seccomp_inspection_is_exact(
    security_option: object,
) -> bool:
    """Match Docker's inspected inline seccomp JSON to the pinned profile."""

    if type(security_option) is not str or not security_option.startswith("seccomp="):
        return False
    serialized_profile = security_option.removeprefix("seccomp=")
    try:
        candidate_bytes = serialized_profile.encode("utf-8")
    except UnicodeError:
        return False
    if not 1 <= len(candidate_bytes) <= _MAX_PROFILE_BYTES:
        return False
    try:
        _, approved_bytes = _read_verified_profile()
        approved_canonical = _canonical_seccomp_json(approved_bytes)
        candidate_canonical = _canonical_seccomp_json(candidate_bytes)
    except (CodexWorkspaceWriteSeccompError, UnicodeError, ValueError, TypeError):
        return False
    return hmac.compare_digest(
        hashlib.sha256(candidate_canonical).digest(),
        hashlib.sha256(approved_canonical).digest(),
    )


def _canonical_seccomp_json(content: bytes) -> bytes:
    value = json.loads(
        content,
        object_pairs_hook=_unique_json_object,
        parse_constant=lambda _constant: (_ for _ in ()).throw(ValueError()),
    )
    if type(value) is not dict:
        raise ValueError("seccomp profile must be a JSON object")
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if type(key) is not str or key in value:
            raise ValueError("seccomp profile contains duplicate or invalid keys")
        value[key] = item
    return value


def _write_all(descriptor: int, content: bytes) -> None:
    remaining = memoryview(content)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("short write while staging the seccomp profile")
        remaining = remaining[written:]


@contextmanager
def staged_codex_workspace_write_seccomp_security_opt(
    profile_path: Path | None = None,
) -> Iterator[str]:
    """Yield a private immutable copy for the complete Docker create call.

    Docker reopens a ``seccomp=<path>`` argument after the caller has built the
    command.  Returning the verified source path would therefore leave a
    check/use replacement window.  The staged path contains exactly the bytes
    read and hashed through the no-follow source descriptor and is removed only
    after the caller leaves this context.
    """

    _, content = _read_verified_profile(profile_path)
    try:
        temporary_directory = tempfile.TemporaryDirectory(
            prefix="agent-memory-lab-codex-seccomp-",
            ignore_cleanup_errors=True,
        )
    except OSError as error:
        raise CodexWorkspaceWriteSeccompError(
            "Codex workspace-write seccomp profile could not be staged"
        ) from error
    with temporary_directory as directory:
        try:
            root = Path(directory)
            os.chmod(root, 0o700)
            target = root / "profile.json"
            flags = (
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0)
            )
            descriptor = os.open(target, flags, 0o400)
            try:
                os.fchmod(descriptor, 0o400)
                _write_all(descriptor, content)
                os.fsync(descriptor)
                metadata = os.fstat(descriptor)
                if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o400:
                    raise OSError("staged seccomp profile is not an immutable regular file")
            finally:
                os.close(descriptor)
        except OSError as error:
            raise CodexWorkspaceWriteSeccompError(
                "Codex workspace-write seccomp profile could not be staged"
            ) from error
        yield f"seccomp={target}"
