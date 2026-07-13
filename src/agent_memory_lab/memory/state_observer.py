"""Harness-owned, symlink-safe filesystem observation for memory surfaces."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path, PurePosixPath
from typing import Protocol

from agent_memory_lab.models.memory import MemoryStateView
from agent_memory_lab.models.memory_observation import (
    HarnessOwnedMemorySurface,
    MemorySurfaceDiff,
    MemorySurfaceKind,
    MemorySurfaceObservation,
    MemorySurfaceSnapshot,
)


class MemorySurfaceObservationError(RuntimeError):
    pass


class _Digest(Protocol):
    def update(self, data: bytes, /) -> None:
        ...


class MemorySurfaceObserver:
    """Capture immutable surface/state snapshots and derive deterministic diffs."""

    def capture(
        self,
        surfaces: tuple[HarnessOwnedMemorySurface, ...],
        *,
        memory_state_view: MemoryStateView,
    ) -> MemorySurfaceSnapshot:
        if not isinstance(surfaces, tuple) or any(
            not isinstance(surface, HarnessOwnedMemorySurface) for surface in surfaces
        ):
            raise ValueError("surfaces must be a tuple of HarnessOwnedMemorySurface values")
        if not isinstance(memory_state_view, MemoryStateView):
            raise ValueError("memory_state_view must be a MemoryStateView")
        identities = tuple(
            (surface.contribution_id, surface.integration_point, surface.path)
            for surface in surfaces
        )
        if len(identities) != len(set(identities)):
            raise ValueError("observed contribution paths must be unique")
        return MemorySurfaceSnapshot(
            surfaces=tuple(self._observe(surface) for surface in surfaces),
            memory_state_view=memory_state_view,
        )

    @staticmethod
    def diff(
        before: MemorySurfaceSnapshot,
        after: MemorySurfaceSnapshot,
    ) -> MemorySurfaceDiff:
        return MemorySurfaceDiff.between(before, after)

    @staticmethod
    def _observe(surface: HarnessOwnedMemorySurface) -> MemorySurfaceObservation:
        try:
            metadata = os.lstat(surface.path)
        except FileNotFoundError:
            return MemorySurfaceObservation(
                contribution_id=surface.contribution_id,
                integration_point=surface.integration_point,
                path=surface.path,
                present=False,
                kind=MemorySurfaceKind.ABSENT,
                content_sha256=None,
            )
        try:
            kind, content_sha256 = _kind_and_hash(surface.path, metadata)
        except OSError as error:
            raise MemorySurfaceObservationError(
                f"could not safely observe contribution {surface.contribution_id!r}"
            ) from error
        return MemorySurfaceObservation(
            contribution_id=surface.contribution_id,
            integration_point=surface.integration_point,
            path=surface.path,
            present=True,
            kind=kind,
            content_sha256=content_sha256,
        )


def _kind_and_hash(path: Path, metadata: os.stat_result) -> tuple[MemorySurfaceKind, str | None]:
    if stat.S_ISREG(metadata.st_mode):
        return MemorySurfaceKind.REGULAR_FILE, _hash_regular_path(path, metadata)
    if stat.S_ISDIR(metadata.st_mode):
        return MemorySurfaceKind.DIRECTORY_TREE, _hash_directory_path(path, metadata)
    if stat.S_ISLNK(metadata.st_mode):
        target = os.readlink(path)
        return MemorySurfaceKind.SYMBOLIC_LINK, _hash_fields(b"symbolic-link", os.fsencode(target))
    return MemorySurfaceKind.OTHER, None


def _hash_regular_path(path: Path, expected: os.stat_result) -> str:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise OSError("O_NOFOLLOW is required for safe surface observation")
    descriptor = os.open(path, flags | no_follow)
    try:
        return _hash_regular_descriptor(descriptor, expected)
    finally:
        os.close(descriptor)


def _hash_regular_descriptor(descriptor: int, expected: os.stat_result) -> str:
    actual = os.fstat(descriptor)
    if (
        not stat.S_ISREG(actual.st_mode)
        or actual.st_dev != expected.st_dev
        or actual.st_ino != expected.st_ino
    ):
        raise OSError("surface changed while it was being observed")
    digest = hashlib.sha256()
    while True:
        block = os.read(descriptor, 1024 * 1024)
        if not block:
            return digest.hexdigest()
        digest.update(block)


def _hash_directory_path(path: Path, expected: os.stat_result) -> str:
    directory_flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory_only = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory_only is None:
        raise OSError("O_NOFOLLOW and O_DIRECTORY are required for safe tree observation")
    descriptor = os.open(path, directory_flags | no_follow | directory_only)
    digest = hashlib.sha256()
    try:
        actual = os.fstat(descriptor)
        if (
            not stat.S_ISDIR(actual.st_mode)
            or actual.st_dev != expected.st_dev
            or actual.st_ino != expected.st_ino
        ):
            raise OSError("surface changed while it was being observed")
        _update_tree_digest(digest, descriptor, PurePosixPath("."))
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def _update_tree_digest(
    digest: _Digest,
    directory_descriptor: int,
    relative_directory: PurePosixPath,
) -> None:
    _update_digest_record(digest, b"directory", str(relative_directory).encode("utf-8"))
    with os.scandir(directory_descriptor) as iterator:
        names = sorted(entry.name for entry in iterator)
    for name in names:
        metadata = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
        relative_path = relative_directory / name
        encoded_path = str(relative_path).encode("utf-8", errors="surrogateescape")
        if stat.S_ISREG(metadata.st_mode):
            flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | os.O_NOFOLLOW
            child = os.open(name, flags, dir_fd=directory_descriptor)
            try:
                content_sha256 = _hash_regular_descriptor(child, metadata)
            finally:
                os.close(child)
            _update_digest_record(
                digest,
                b"regular-file",
                encoded_path,
                content_sha256.encode("ascii"),
            )
        elif stat.S_ISDIR(metadata.st_mode):
            flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | os.O_NOFOLLOW | os.O_DIRECTORY
            child = os.open(name, flags, dir_fd=directory_descriptor)
            try:
                actual = os.fstat(child)
                if actual.st_dev != metadata.st_dev or actual.st_ino != metadata.st_ino:
                    raise OSError("surface changed while it was being observed")
                _update_tree_digest(digest, child, relative_path)
            finally:
                os.close(child)
        elif stat.S_ISLNK(metadata.st_mode):
            link_target = os.readlink(name, dir_fd=directory_descriptor)
            _update_digest_record(digest, b"symbolic-link", encoded_path, os.fsencode(link_target))
        else:
            _update_digest_record(
                digest,
                b"other",
                encoded_path,
                str(stat.S_IFMT(metadata.st_mode)).encode("ascii"),
            )


def _hash_fields(*fields: bytes) -> str:
    digest = hashlib.sha256()
    _update_digest_record(digest, *fields)
    return digest.hexdigest()


def _update_digest_record(digest: _Digest, *fields: bytes) -> None:
    for field in fields:
        digest.update(len(field).to_bytes(8, "big"))
        digest.update(field)
