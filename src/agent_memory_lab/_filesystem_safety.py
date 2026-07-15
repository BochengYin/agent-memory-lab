"""Small shared filesystem primitives that preserve link-safe identity checks."""

from __future__ import annotations

import hashlib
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


def is_provisional_readonly_mode(mode: int) -> bool:
    """Return whether a create-to-0444 file is still in a safe provisional mode."""

    permissions = stat.S_IMODE(mode)
    return permissions & ~0o444 == 0
