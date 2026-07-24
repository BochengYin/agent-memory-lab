"""Small shared filesystem primitives that preserve link-safe identity checks."""

from __future__ import annotations

import hashlib
import hmac
import os
import stat
from pathlib import Path


def hash_regular_file(path: Path) -> str:
    """Hash one unchanged regular file without following symbolic links."""

    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise OSError("hash source must be a real regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        opened_metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened_metadata.st_mode)
            or opened_metadata.st_dev != metadata.st_dev
            or opened_metadata.st_ino != metadata.st_ino
            or stat.S_IMODE(opened_metadata.st_mode) != stat.S_IMODE(metadata.st_mode)
        ):
            raise OSError("hash source identity changed before open")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def _same_file_identity(expected: os.stat_result, observed: os.stat_result) -> bool:
    return (
        stat.S_ISREG(observed.st_mode)
        and observed.st_dev == expected.st_dev
        and observed.st_ino == expected.st_ino
        and stat.S_IMODE(observed.st_mode) == stat.S_IMODE(expected.st_mode)
        and observed.st_uid == expected.st_uid
        and observed.st_size == expected.st_size
        and observed.st_mtime_ns == expected.st_mtime_ns
        and observed.st_ctime_ns == expected.st_ctime_ns
    )


def _write_all(descriptor: int, content: bytes) -> None:
    offset = 0
    while offset < len(content):
        written = os.write(descriptor, content[offset:])
        if written <= 0:
            raise OSError("verified file copy made no progress")
        offset += written


def copy_verified_regular_file(
    source: Path,
    target: Path,
    *,
    expected_sha256: str,
) -> None:
    """Copy and hash the same no-follow source descriptor into a new sealed file."""

    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise OSError("O_NOFOLLOW is required for verified file copies")
    source_metadata = source.lstat()
    if stat.S_ISLNK(source_metadata.st_mode) or not stat.S_ISREG(source_metadata.st_mode):
        raise OSError("verified copy source must be a real regular file")
    source_descriptor: int | None = None
    target_descriptor: int | None = None
    target_metadata: os.stat_result | None = None
    try:
        source_descriptor = os.open(source, os.O_RDONLY | no_follow)
        if not _same_file_identity(source_metadata, os.fstat(source_descriptor)):
            raise OSError("verified copy source identity changed before open")
        target_descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow,
            0o400,
        )
        digest = hashlib.sha256()
        while chunk := os.read(source_descriptor, 1024 * 1024):
            digest.update(chunk)
            _write_all(target_descriptor, chunk)
        os.fsync(target_descriptor)
        if not (
            _same_file_identity(source_metadata, os.fstat(source_descriptor))
            and _same_file_identity(source_metadata, source.lstat())
        ):
            raise OSError("verified copy source changed while being copied")
        if not hmac.compare_digest(digest.hexdigest(), expected_sha256):
            raise OSError("verified copy source hash mismatch")
        os.fchmod(target_descriptor, 0o444)
        os.fsync(target_descriptor)
        target_metadata = os.fstat(target_descriptor)
        target_path_metadata = target.lstat()
        if not (
            stat.S_ISREG(target_metadata.st_mode)
            and target_path_metadata.st_dev == target_metadata.st_dev
            and target_path_metadata.st_ino == target_metadata.st_ino
            and stat.S_IMODE(target_path_metadata.st_mode) == 0o444
        ):
            raise OSError("verified copy target identity changed")
    finally:
        if target_descriptor is not None:
            os.close(target_descriptor)
        if source_descriptor is not None:
            os.close(source_descriptor)

    if target_metadata is None or not hmac.compare_digest(
        hash_regular_file(target), expected_sha256
    ):
        raise OSError("verified copy target hash mismatch")


def is_provisional_readonly_mode(mode: int) -> bool:
    """Return whether a create-to-0444 file is still in a safe provisional mode."""

    permissions = stat.S_IMODE(mode)
    return permissions & ~0o444 == 0
