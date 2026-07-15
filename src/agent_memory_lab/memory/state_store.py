"""Run-owned durable memory state allocation and observation."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
from pathlib import Path, PurePosixPath
from typing import Protocol

from agent_memory_lab.models.memory import (
    DeterministicFileInitializer,
    MemoryStateMount,
    MemoryStatePackageSeal,
    MemoryStateScope,
    MemoryStateScopeView,
    MemoryStateView,
    validate_stable_identifier,
)


class MemoryStateStoreError(RuntimeError):
    pass


class MemoryStateContentViolation(MemoryStateStoreError):
    """A declared state scope contains a node the protocol does not permit."""

    def __init__(self, *, relative_path: PurePosixPath, content_kind: str) -> None:
        self.relative_path = relative_path
        self.content_kind = content_kind
        super().__init__(
            "memory state may contain only regular files, directories, and symbolic links; "
            f"found {content_kind} at {relative_path}"
        )


class MemoryStatePackageTampered(MemoryStateStoreError):
    """Package-managed state no longer matches its deterministic initializer."""

    def __init__(self, relative_path: PurePosixPath) -> None:
        self.relative_path = relative_path
        super().__init__(f"package-managed memory state changed at {relative_path}")


class _Digest(Protocol):
    def update(self, data: bytes, /) -> None: ...


_INITIALIZER_STAGING_ROOT = PurePosixPath(".initializer-staging")


class RunMemoryStateStore:
    """Own durable state for exactly one BenchmarkRun.

    The caller supplies the harness-owned base directory explicitly. The store never
    discovers a home directory or another host path implicitly.
    """

    def __init__(self, base_directory: Path, *, benchmark_run_id: str) -> None:
        if not isinstance(base_directory, Path):
            raise ValueError("base_directory must be a Path")
        validate_stable_identifier("benchmark_run_id", benchmark_run_id)
        self.benchmark_run_id = benchmark_run_id
        self.root = base_directory / benchmark_run_id
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise MemoryStateStoreError("run memory state root must be a real directory")
        self._scope_definitions: dict[str, MemoryStateScope] = {}
        self._scope_owners: dict[str, str] = {}

    def scope_root(self, scope: MemoryStateScope) -> Path:
        """Create or return the isolated physical root for a declared scope."""

        self._register_scope(scope)
        root = self._physical_scope_root(scope)
        self._mkdir_without_symlink_components(root)
        return root

    def materialize_mount(self, scope: MemoryStateScope, mount: MemoryStateMount) -> Path:
        """Create a scope root and seed it only while it is still empty."""

        if not isinstance(scope, MemoryStateScope):
            raise ValueError("scope must be a MemoryStateScope")
        if not isinstance(mount, MemoryStateMount):
            raise ValueError("mount must be a MemoryStateMount")
        if mount.state_scope_id != scope.scope_id:
            raise MemoryStateStoreError("mount state_scope_id must match the scope")
        existing_owner = self._scope_owners.get(scope.scope_id)
        if existing_owner is not None and existing_owner != mount.owner:
            raise MemoryStateStoreError("a memory state scope cannot change owner within a run")
        self._scope_owners[scope.scope_id] = mount.owner

        self._register_scope(scope)
        root = self._physical_scope_root(scope)
        self._mkdir_without_symlink_components(root.parent)
        root_preexisted = os.path.lexists(root)
        if root_preexisted:
            self._require_real_directory(root, label="memory state scope root")
            with os.scandir(root) as entries:
                is_empty = next(entries, None) is None
        else:
            is_empty = True
        if not is_empty or mount.initializer is None or not mount.initializer.files:
            self._mkdir_without_symlink_components(root)
            self._materialize_writable_directories(scope, root)
            return root

        staging_root = self._initializer_staging_root(scope)
        publish_attempted = False
        try:
            self._prepare_initializer_staging_root(staging_root)
            for initial_file in mount.initializer.files:
                destination = staging_root.joinpath(*initial_file.relative_path.parts)
                self._mkdir_without_symlink_components(destination.parent)
                with destination.open("xb") as stream:
                    stream.write(initial_file.content)
                    stream.flush()
                    os.fsync(stream.fileno())
            self._fsync_directory_tree(staging_root)
            publish_attempted = True
            os.replace(staging_root, root)
            self._fsync_directory(root.parent)
        except BaseException:
            try:
                self._rollback_initializer_publish(
                    staging_root=staging_root,
                    scope_root=root,
                    publish_attempted=publish_attempted,
                    restore_empty_scope_root=root_preexisted,
                )
            except BaseException as rollback_error:
                raise MemoryStateStoreError(
                    "memory state initializer failed and its atomic publish could not roll back"
                ) from rollback_error
            raise
        self._materialize_writable_directories(scope, root)
        return root

    def build_view(self, scopes: tuple[MemoryStateScope, ...]) -> MemoryStateView:
        """Observe declared state roots without following links out of the store."""

        if not isinstance(scopes, tuple) or any(
            not isinstance(scope, MemoryStateScope) for scope in scopes
        ):
            raise ValueError("scopes must be a tuple of MemoryStateScope values")
        scope_ids = tuple(scope.scope_id for scope in scopes)
        if len(scope_ids) != len(set(scope_ids)):
            raise MemoryStateStoreError("state view scope ids must be unique")
        return MemoryStateView(
            scopes=tuple(
                MemoryStateScopeView(
                    scope_id=scope.scope_id,
                    content_sha256=_hash_state_tree(self.scope_root(scope)),
                )
                for scope in scopes
            )
        )

    def verify_package_managed_paths(
        self,
        scope: MemoryStateScope,
        mount: MemoryStateMount,
    ) -> tuple[MemoryStatePackageSeal, ...]:
        """Verify package-owned paths against initializer-derived exact seals."""

        if mount.state_scope_id != scope.scope_id:
            raise MemoryStateStoreError("mount state_scope_id must match the scope")
        policy = scope.path_policy
        if policy is None or not policy.package_managed_readonly_paths:
            return ()
        if mount.initializer is None:
            raise MemoryStateStoreError(
                "package-managed memory state requires a deterministic initializer"
            )
        root = self.scope_root(scope)
        seals: list[MemoryStatePackageSeal] = []
        for relative_path in policy.package_managed_readonly_paths:
            expected = _hash_initialized_package_path(
                mount.initializer,
                relative_path,
            )
            seals.append(MemoryStatePackageSeal(relative_path, expected))
        sealed_paths = tuple(seals)
        verify_memory_state_package_seals(root, sealed_paths)
        return sealed_paths

    def _register_scope(self, scope: MemoryStateScope) -> None:
        if not isinstance(scope, MemoryStateScope):
            raise ValueError("scope must be a MemoryStateScope")
        existing = self._scope_definitions.get(scope.scope_id)
        if existing is not None:
            if existing != scope:
                raise MemoryStateStoreError(
                    "a scope definition cannot change within a BenchmarkRun"
                )
            return
        if _paths_overlap(scope.relative_path, _INITIALIZER_STAGING_ROOT):
            raise MemoryStateStoreError(
                "memory state scope path overlaps the run-owned initializer staging root"
            )
        for other in self._scope_definitions.values():
            if _paths_overlap(scope.relative_path, other.relative_path):
                raise MemoryStateStoreError("memory state scope paths must not overlap")
        self._scope_definitions[scope.scope_id] = scope

    def _physical_scope_root(self, scope: MemoryStateScope) -> Path:
        return self.root.joinpath(*scope.relative_path.parts)

    def _initializer_staging_root(self, scope: MemoryStateScope) -> Path:
        return self.root / _INITIALIZER_STAGING_ROOT.name / scope.scope_id

    def _prepare_initializer_staging_root(self, staging_root: Path) -> None:
        self._mkdir_without_symlink_components(staging_root.parent)
        if os.path.lexists(staging_root):
            self._remove_real_directory_tree(staging_root)
        staging_root.mkdir()
        self._fsync_directory(staging_root.parent)

    def _materialize_writable_directories(
        self,
        scope: MemoryStateScope,
        scope_root: Path,
    ) -> None:
        policy = scope.path_policy
        if policy is None:
            return
        for relative_path in sorted(
            policy.writable_directories,
            key=lambda path: (len(path.parts), os.fsencode(str(path))),
        ):
            directory = scope_root.joinpath(*relative_path.parts)
            existed = os.path.lexists(directory)
            self._mkdir_without_symlink_components(directory)
            if not existed:
                self._fsync_directory(directory.parent)

    def _rollback_initializer_publish(
        self,
        *,
        staging_root: Path,
        scope_root: Path,
        publish_attempted: bool,
        restore_empty_scope_root: bool,
    ) -> None:
        if publish_attempted and not os.path.lexists(staging_root) and os.path.lexists(scope_root):
            self._require_real_directory(scope_root, label="published memory state scope root")
            try:
                os.replace(scope_root, staging_root)
            except OSError:
                self._remove_real_directory_tree(scope_root)
        if os.path.lexists(staging_root):
            self._remove_real_directory_tree(staging_root)
        if restore_empty_scope_root and not os.path.lexists(scope_root):
            self._mkdir_without_symlink_components(scope_root)
            self._fsync_directory(scope_root.parent)

    def _remove_real_directory_tree(self, directory: Path) -> None:
        self._require_real_directory(directory, label="initializer staging path")
        shutil.rmtree(directory)
        self._fsync_directory(directory.parent)

    def _fsync_directory_tree(self, root: Path) -> None:
        def raise_walk_error(error: OSError) -> None:
            raise error

        directories = [
            Path(directory)
            for directory, _, _ in os.walk(root, topdown=False, onerror=raise_walk_error)
        ]
        for directory in directories:
            self._fsync_directory(directory)

    @staticmethod
    def _fsync_directory(directory: Path) -> None:
        flags = (
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        descriptor = os.open(directory, flags)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @staticmethod
    def _require_real_directory(directory: Path, *, label: str) -> None:
        if directory.is_symlink() or not directory.is_dir():
            raise MemoryStateStoreError(f"{label} must be a real directory")

    def _mkdir_without_symlink_components(self, directory: Path) -> None:
        try:
            relative_parts = directory.relative_to(self.root).parts
        except ValueError as error:
            raise MemoryStateStoreError("state path escaped the run root") from error
        current = self.root
        for part in relative_parts:
            current = current / part
            if current.is_symlink():
                raise MemoryStateStoreError("state path contains a symbolic-link directory")
            try:
                current.mkdir()
            except FileExistsError:
                if not current.is_dir() or current.is_symlink():
                    raise MemoryStateStoreError(
                        "state path component must be a real directory"
                    ) from None


def _paths_overlap(first: PurePosixPath, second: PurePosixPath) -> bool:
    return first == second or first in second.parents or second in first.parents


def _hash_state_tree(root: Path) -> str:
    digest = hashlib.sha256(b"agent-memory-lab:memory-state-tree:v1\0")
    try:
        root_metadata = os.stat(root, follow_symlinks=False)
    except OSError as error:
        raise MemoryStateStoreError("failed to inspect a memory state root safely") from error
    descriptor = _open_verified_directory(root, expected=root_metadata)
    try:
        _update_state_tree_digest(digest, descriptor, PurePosixPath("."))
    finally:
        os.close(descriptor)
    return digest.hexdigest()


_PACKAGE_PATH_DIGEST_PREFIX = b"agent-memory-lab:package-managed-path:v1\0"


def verify_memory_state_package_seals(
    state_root: Path,
    seals: tuple[MemoryStatePackageSeal, ...],
) -> None:
    """Fail closed unless every package-managed path matches its exact seal."""

    if not isinstance(state_root, Path):
        raise ValueError("state_root must be a Path")
    if type(seals) is not tuple or any(type(seal) is not MemoryStatePackageSeal for seal in seals):
        raise ValueError("seals must be a tuple of MemoryStatePackageSeal values")
    for seal in seals:
        try:
            observed = _hash_package_managed_path(state_root, seal.relative_path)
        except (MemoryStateStoreError, OSError) as error:
            raise MemoryStatePackageTampered(seal.relative_path) from error
        if observed != seal.content_sha256:
            raise MemoryStatePackageTampered(seal.relative_path)


def _hash_initialized_package_path(
    initializer: DeterministicFileInitializer,
    package_path: PurePosixPath,
) -> str:
    matching_file = next(
        (file for file in initializer.files if file.relative_path == package_path),
        None,
    )
    descendants = tuple(
        file for file in initializer.files if package_path in file.relative_path.parents
    )
    digest = hashlib.sha256(_PACKAGE_PATH_DIGEST_PREFIX)
    if matching_file is not None:
        digest.update(b"F")
        digest.update(hashlib.sha256(matching_file.content).digest())
        return digest.hexdigest()
    if not descendants:
        raise MemoryStateStoreError(
            "package-managed state path is not covered by the deterministic initializer"
        )
    tree: dict[str, object] = {}
    for file in descendants:
        relative = file.relative_path.relative_to(package_path)
        directory = tree
        for part in relative.parts[:-1]:
            child = directory.setdefault(part, {})
            if not isinstance(child, dict):
                raise MemoryStateStoreError(
                    "package-managed initializer contains conflicting paths"
                )
            directory = child
        directory[relative.parts[-1]] = file.content
    digest.update(b"D")
    _update_initialized_tree_digest(digest, tree, PurePosixPath("."))
    return digest.hexdigest()


def _update_initialized_tree_digest(
    digest: _Digest,
    tree: dict[str, object],
    relative_directory: PurePosixPath,
) -> None:
    for name in sorted(tree, key=os.fsencode):
        relative_path = relative_directory / name
        encoded_path = os.fsencode(str(relative_path))
        digest.update(len(encoded_path).to_bytes(8, "big"))
        digest.update(encoded_path)
        value = tree[name]
        if isinstance(value, bytes):
            digest.update(b"F")
            digest.update(hashlib.sha256(value).digest())
            continue
        if not isinstance(value, dict):
            raise MemoryStateStoreError("package-managed initializer contains an unsupported value")
        digest.update(b"D")
        _update_initialized_tree_digest(digest, value, relative_path)


def _hash_package_managed_path(
    root: Path,
    relative_path: PurePosixPath,
) -> str:
    parent_descriptor, name = _open_state_relative_parent(root, relative_path)
    try:
        metadata = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
        digest = hashlib.sha256(_PACKAGE_PATH_DIGEST_PREFIX)
        if stat.S_ISREG(metadata.st_mode):
            digest.update(b"F")
            digest.update(
                _hash_verified_regular_file(
                    parent_descriptor,
                    name,
                    expected=metadata,
                )
            )
        elif stat.S_ISDIR(metadata.st_mode):
            digest.update(b"D")
            directory_descriptor = _open_verified_directory(
                name,
                expected=metadata,
                dir_fd=parent_descriptor,
            )
            try:
                _update_state_tree_digest(
                    digest,
                    directory_descriptor,
                    PurePosixPath("."),
                )
            finally:
                os.close(directory_descriptor)
        else:
            raise MemoryStateStoreError(
                "package-managed state path must be a regular file or directory"
            )
        return digest.hexdigest()
    finally:
        os.close(parent_descriptor)


def _open_state_relative_parent(
    root: Path,
    relative_path: PurePosixPath,
) -> tuple[int, str]:
    root_metadata = os.stat(root, follow_symlinks=False)
    descriptor = _open_verified_directory(root, expected=root_metadata)
    try:
        for part in relative_path.parts[:-1]:
            metadata = os.stat(part, dir_fd=descriptor, follow_symlinks=False)
            if not stat.S_ISDIR(metadata.st_mode):
                raise MemoryStateStoreError(
                    "package-managed state path contains a non-directory component"
                )
            child_descriptor = _open_verified_directory(
                part,
                expected=metadata,
                dir_fd=descriptor,
            )
            os.close(descriptor)
            descriptor = child_descriptor
        return descriptor, relative_path.parts[-1]
    except BaseException:
        os.close(descriptor)
        raise


def _update_state_tree_digest(
    digest: _Digest,
    directory_descriptor: int,
    relative_directory: PurePosixPath,
) -> None:
    try:
        with os.scandir(directory_descriptor) as stream:
            names = sorted((entry.name for entry in stream), key=os.fsencode)
    except OSError as error:
        raise MemoryStateStoreError("failed to enumerate a memory state directory") from error

    for name in names:
        relative_path = relative_directory / name
        encoded_path = os.fsencode(str(relative_path))
        digest.update(len(encoded_path).to_bytes(8, "big"))
        digest.update(encoded_path)
        try:
            metadata = os.stat(name, dir_fd=directory_descriptor, follow_symlinks=False)
            if stat.S_ISREG(metadata.st_mode):
                digest.update(b"F")
                digest.update(
                    _hash_verified_regular_file(
                        directory_descriptor,
                        name,
                        expected=metadata,
                    )
                )
            elif stat.S_ISDIR(metadata.st_mode):
                digest.update(b"D")
                child_descriptor = _open_verified_directory(
                    name,
                    expected=metadata,
                    dir_fd=directory_descriptor,
                )
                try:
                    _update_state_tree_digest(digest, child_descriptor, relative_path)
                finally:
                    os.close(child_descriptor)
            elif stat.S_ISLNK(metadata.st_mode):
                digest.update(b"L")
                target = os.fsencode(os.readlink(name, dir_fd=directory_descriptor))
                current_metadata = os.stat(
                    name,
                    dir_fd=directory_descriptor,
                    follow_symlinks=False,
                )
                _require_same_inode(
                    current_metadata,
                    expected=metadata,
                    expected_kind=stat.S_IFLNK,
                )
                digest.update(len(target).to_bytes(8, "big"))
                digest.update(target)
            else:
                raise MemoryStateContentViolation(
                    relative_path=relative_path,
                    content_kind=_special_content_kind(metadata.st_mode),
                )
        except MemoryStateStoreError:
            raise
        except OSError as error:
            raise MemoryStateStoreError("failed to observe memory state safely") from error


def _open_verified_directory(
    path: os.PathLike[str] | str,
    *,
    expected: os.stat_result,
    dir_fd: int | None = None,
) -> int:
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory_only = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory_only is None:
        raise MemoryStateStoreError(
            "O_NOFOLLOW and O_DIRECTORY are required for safe memory state observation"
        )
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | no_follow | directory_only
    try:
        descriptor = os.open(path, flags, dir_fd=dir_fd)
    except OSError as error:
        raise MemoryStateStoreError("failed to open a memory state directory safely") from error
    try:
        _require_same_inode(
            os.fstat(descriptor),
            expected=expected,
            expected_kind=stat.S_IFDIR,
        )
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _hash_verified_regular_file(
    directory_descriptor: int,
    name: str,
    *,
    expected: os.stat_result,
) -> bytes:
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise MemoryStateStoreError("O_NOFOLLOW is required for safe memory state observation")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | no_follow
    try:
        descriptor = os.open(name, flags, dir_fd=directory_descriptor)
    except OSError as error:
        raise MemoryStateStoreError("failed to open a memory state file safely") from error
    try:
        _require_same_inode(
            os.fstat(descriptor),
            expected=expected,
            expected_kind=stat.S_IFREG,
        )
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
        return digest.digest()
    finally:
        os.close(descriptor)


def _require_same_inode(
    actual: os.stat_result,
    *,
    expected: os.stat_result,
    expected_kind: int,
) -> None:
    if (
        stat.S_IFMT(actual.st_mode) != expected_kind
        or actual.st_dev != expected.st_dev
        or actual.st_ino != expected.st_ino
    ):
        raise MemoryStateStoreError("memory state changed while it was being observed")


def _special_content_kind(mode: int) -> str:
    if stat.S_ISFIFO(mode):
        return "fifo"
    if stat.S_ISSOCK(mode):
        return "socket"
    if stat.S_ISCHR(mode):
        return "character-device"
    if stat.S_ISBLK(mode):
        return "block-device"
    return "special-file"
