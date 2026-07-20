#!/usr/bin/env python3
"""Build one private, hash-addressable Keychain helper binary on macOS."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

_SOURCE = Path(__file__).with_name("main.swift")
_XCRUN = "/usr/bin/xcrun"
_HELPER_NAME = "agent-memory-lab-oauth-keychain"
_MAXIMUM_BINARY_BYTES = 4 * 1024 * 1024


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    arguments = parser.parse_args()
    temporary: Path | None = None
    try:
        output = _strict_output_path(arguments.output)
        parent = output.parent
        _require_private_parent(parent)
        with tempfile.TemporaryDirectory(prefix="aml-swift-module-cache-") as cache:
            candidate = parent / f".{_HELPER_NAME}.build"
            temporary_descriptor = os.open(
                candidate,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
            )
            temporary = candidate
            os.close(temporary_descriptor)
            temporary.unlink()
            completed = subprocess.run(
                (
                    _XCRUN,
                    "swiftc",
                    "-module-cache-path",
                    cache,
                    "-module-name",
                    "AgentMemoryLabOAuthKeychain",
                    "-Xlinker",
                    "-no_uuid",
                    str(_SOURCE),
                    "-o",
                    str(temporary),
                ),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                close_fds=True,
                env={
                    "LANG": "C",
                    "LC_ALL": "C",
                    "PATH": "/usr/bin:/bin",
                },
                timeout=120,
            )
            if completed.returncode != 0:
                raise RuntimeError
            os.chmod(temporary, 0o500, follow_symlinks=False)
            content_sha256 = _validate_and_hash(temporary)
            descriptor = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.replace(temporary, output)
            parent_descriptor = os.open(
                parent,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
            )
            try:
                os.fsync(parent_descriptor)
            finally:
                os.close(parent_descriptor)
        print(
            json.dumps(
                {
                    "content_sha256": content_sha256,
                    "mode": "0500",
                    "output": str(output),
                    "schema": "agent-memory-lab.project-oauth-keychain-helper-build/v1",
                },
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        return 0
    except BaseException:
        print("project OAuth Keychain helper build failed", file=sys.stderr)
        return 1
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink()


def _strict_output_path(value: Path) -> Path:
    if (
        not value.is_absolute()
        or value.name != _HELPER_NAME
        or ".." in value.parts
        or "\x00" in str(value)
    ):
        raise RuntimeError
    return value


def _require_private_parent(parent: Path) -> None:
    value = os.lstat(parent)
    if (
        stat.S_ISLNK(value.st_mode)
        or not stat.S_ISDIR(value.st_mode)
        or value.st_uid != os.geteuid()
        or stat.S_IMODE(value.st_mode) != 0o700
    ):
        raise RuntimeError


def _validate_and_hash(path: Path) -> str:
    value = os.lstat(path)
    if (
        stat.S_ISLNK(value.st_mode)
        or not stat.S_ISREG(value.st_mode)
        or value.st_uid != os.geteuid()
        or stat.S_IMODE(value.st_mode) != 0o500
        or value.st_nlink != 1
        or not 1 <= value.st_size <= _MAXIMUM_BINARY_BYTES
    ):
        raise RuntimeError
    digest = hashlib.sha256()
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        while True:
            chunk = os.read(descriptor, 64 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    finally:
        os.close(descriptor)
    return digest.hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
