from __future__ import annotations

import os
import socket
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.execution.host_deadline import HostDeadlineExpired
from agent_memory_lab.memory import state_store as state_store_module
from agent_memory_lab.memory.state_store import (
    MemoryStateContentViolation,
    MemoryStatePackageTampered,
    MemoryStateStoreError,
    RunMemoryStateStore,
)
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.memory import (
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryAuditPolicy,
    MemoryIntegrationPoint,
    MemoryMountTarget,
    MemorySetupPlan,
    MemoryStateMount,
    MemoryStatePathPolicy,
    MemoryStateScope,
    MemoryStateScopeView,
    MemoryStateView,
    WorkspaceOverlay,
)


def _scope() -> MemoryStateScope:
    return MemoryStateScope(
        scope_id="repo-memory",
        relative_path=PurePosixPath("repo/ai-wiki"),
        writable=True,
    )


def _mount(*, initial_content: bytes = b"starter\n") -> MemoryStateMount:
    return MemoryStateMount(
        contribution_id="repo-memory-mount",
        owner="ai-wiki@0.1.40",
        state_scope_id="repo-memory",
        mount_path=PurePosixPath("ai-wiki"),
        initializer=DeterministicFileInitializer(
            files=(
                DeterministicFile(
                    relative_path=PurePosixPath("index.md"),
                    content=initial_content,
                ),
            )
        ),
    )


def _mount_with_two_initial_files() -> MemoryStateMount:
    return MemoryStateMount(
        contribution_id="repo-memory-mount",
        owner="ai-wiki@0.1.40",
        state_scope_id="repo-memory",
        mount_path=PurePosixPath("ai-wiki"),
        initializer=DeterministicFileInitializer(
            files=(
                DeterministicFile(PurePosixPath("first.md"), b"first\n"),
                DeterministicFile(PurePosixPath("nested/second.md"), b"second\n"),
            )
        ),
    )


@pytest.mark.parametrize("reserved", (".codex", ".claude/hooks"))
def test_agent_home_memory_mount_rejects_provider_control_namespaces(reserved: str) -> None:
    with pytest.raises(ValueError, match="provider control namespace"):
        MemoryStateMount(
            contribution_id="unsafe-home-mount",
            owner="mechanism",
            state_scope_id="state",
            mount_path=PurePosixPath(reserved),
            mount_target=MemoryMountTarget.AGENT_HOME,
        )


def test_run_state_store_initializes_once_and_preserves_state_across_task_views(
    tmp_path: Path,
) -> None:
    store = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    scope = _scope()

    state_root = store.materialize_mount(scope, _mount())
    first_view = store.build_view((scope,))
    (state_root / "index.md").write_bytes(b"captured during task 1\n")

    same_root = store.materialize_mount(
        scope,
        _mount(initial_content=b"must not overwrite accumulated memory\n"),
    )
    second_view = store.build_view((scope,))

    assert same_root == state_root
    assert (same_root / "index.md").read_bytes() == b"captured during task 1\n"
    assert first_view.scopes[0].content_sha256 != second_view.scopes[0].content_sha256


def test_package_managed_state_is_sealed_from_initializer_and_tamper_fails_closed(
    tmp_path: Path,
) -> None:
    store = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    scope = MemoryStateScope(
        scope_id="repo-memory",
        relative_path=PurePosixPath("repo/ai-wiki"),
        writable=True,
        path_policy=MemoryStatePathPolicy(
            writable_files=(PurePosixPath("index.md"),),
            package_managed_readonly_paths=(PurePosixPath("_toolkit"),),
        ),
    )
    mount = MemoryStateMount(
        contribution_id="repo-memory-mount",
        owner="ai-wiki@0.1.40",
        state_scope_id=scope.scope_id,
        mount_path=PurePosixPath("ai-wiki"),
        initializer=DeterministicFileInitializer(
            files=(
                DeterministicFile(PurePosixPath("index.md"), b"user-owned\n"),
                DeterministicFile(
                    PurePosixPath("_toolkit/system.md"),
                    b"package-owned\n",
                ),
            )
        ),
    )

    state_root = store.materialize_mount(scope, mount)
    seals = store.verify_package_managed_paths(scope, mount)
    (state_root / "index.md").write_bytes(b"updated by agent\n")
    assert store.verify_package_managed_paths(scope, mount) == seals

    (state_root / "_toolkit/system.md").write_bytes(b"tampered\n")
    with pytest.raises(MemoryStatePackageTampered, match="package-managed"):
        store.verify_package_managed_paths(scope, mount)


def test_state_store_creates_only_declared_writable_directories(
    tmp_path: Path,
) -> None:
    store = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    scope = MemoryStateScope(
        scope_id="repo-memory",
        relative_path=PurePosixPath("repo/ai-wiki"),
        writable=True,
        path_policy=MemoryStatePathPolicy(
            writable_files=(PurePosixPath("index.md"),),
            writable_directories=(PurePosixPath("_toolkit/metrics"),),
            package_managed_readonly_paths=(PurePosixPath("_toolkit/system.md"),),
        ),
    )
    mount = MemoryStateMount(
        contribution_id="repo-memory-mount",
        owner="ai-wiki@0.1.40",
        state_scope_id=scope.scope_id,
        mount_path=PurePosixPath("ai-wiki"),
        initializer=DeterministicFileInitializer(
            files=(
                DeterministicFile(PurePosixPath("index.md"), b"user-owned\n"),
                DeterministicFile(
                    PurePosixPath("_toolkit/system.md"),
                    b"package-owned\n",
                ),
            )
        ),
    )

    state_root = store.materialize_mount(scope, mount)

    assert (state_root / "_toolkit/metrics").is_dir()
    assert tuple((state_root / "_toolkit/metrics").iterdir()) == ()
    assert not (state_root / "undeclared").exists()


@pytest.mark.parametrize(
    "failure",
    (
        OSError("initializer fsync failed"),
        HostDeadlineExpired("initializer deadline expired"),
    ),
)
def test_state_initializer_fsync_failure_or_timeout_never_leaves_partial_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
) -> None:
    store = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    scope = _scope()
    real_fsync = os.fsync
    regular_file_fsyncs = 0

    def fail_second_regular_file_fsync(descriptor: int) -> None:
        nonlocal regular_file_fsyncs
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            regular_file_fsyncs += 1
            if regular_file_fsyncs == 2:
                raise failure
        real_fsync(descriptor)

    monkeypatch.setattr(state_store_module.os, "fsync", fail_second_regular_file_fsync)

    with pytest.raises(type(failure), match=str(failure)):
        store.materialize_mount(scope, _mount_with_two_initial_files())

    state_root = store.root.joinpath(*scope.relative_path.parts)
    assert not state_root.exists() or not any(state_root.iterdir())
    assert not any(path.is_file() for path in tmp_path.rglob("*"))

    monkeypatch.setattr(state_store_module.os, "fsync", real_fsync)
    retry_root = store.materialize_mount(scope, _mount_with_two_initial_files())

    assert (retry_root / "first.md").read_bytes() == b"first\n"
    assert (retry_root / "nested/second.md").read_bytes() == b"second\n"


@pytest.mark.parametrize("precreate_scope_root", (False, True))
@pytest.mark.parametrize("fail_after_atomic_replace", (False, True))
def test_state_initializer_atomic_replace_failure_rolls_back_for_a_clean_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    precreate_scope_root: bool,
    fail_after_atomic_replace: bool,
) -> None:
    store = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    scope = _scope()
    if precreate_scope_root:
        store.scope_root(scope)
    real_replace = os.replace
    replace_calls = 0
    observed_same_filesystem = False

    def fail_first_replace(source: os.PathLike[str], destination: os.PathLike[str]) -> None:
        nonlocal observed_same_filesystem, replace_calls
        replace_calls += 1
        if replace_calls > 1:
            real_replace(source, destination)
            return
        source_path = Path(source)
        destination_path = Path(destination)
        observed_same_filesystem = (
            source_path.stat().st_dev == destination_path.parent.stat().st_dev
        )
        if fail_after_atomic_replace:
            real_replace(source, destination)
        raise OSError("atomic initializer publish failed")

    monkeypatch.setattr(state_store_module.os, "replace", fail_first_replace)

    with pytest.raises(OSError, match="atomic initializer publish failed"):
        store.materialize_mount(scope, _mount_with_two_initial_files())

    state_root = store.root.joinpath(*scope.relative_path.parts)
    assert replace_calls >= 1
    assert observed_same_filesystem
    assert not state_root.exists() or not any(state_root.iterdir())
    assert not any(path.is_file() for path in tmp_path.rglob("*"))

    monkeypatch.setattr(state_store_module.os, "replace", real_replace)
    retry_root = store.materialize_mount(scope, _mount_with_two_initial_files())

    assert (retry_root / "first.md").read_bytes() == b"first\n"
    assert (retry_root / "nested/second.md").read_bytes() == b"second\n"


def test_run_state_store_isolates_identically_named_scopes_by_benchmark_run(
    tmp_path: Path,
) -> None:
    scope = _scope()
    first = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    second = RunMemoryStateStore(tmp_path, benchmark_run_id="run-b")

    first_root = first.materialize_mount(scope, _mount())
    second_root = second.materialize_mount(scope, _mount())
    (first_root / "index.md").write_bytes(b"run-a memory\n")

    assert first_root != second_root
    assert (second_root / "index.md").read_bytes() == b"starter\n"
    assert first.build_view((scope,)) != second.build_view((scope,))


def test_state_observation_hashes_symlink_identity_without_reading_its_host_target(
    tmp_path: Path,
) -> None:
    host_home = tmp_path / "host-home"
    host_home.mkdir()
    secret = host_home / "credentials"
    secret.write_bytes(b"first secret")
    store = RunMemoryStateStore(tmp_path / "stores", benchmark_run_id="run-a")
    scope = _scope()
    state_root = store.materialize_mount(scope, _mount())
    os.symlink(secret, state_root / "host-home-link")

    before = store.build_view((scope,))
    secret.write_bytes(b"different secret that must never be observed")
    after = store.build_view((scope,))

    assert before == after


def test_state_observation_hash_changes_when_a_symlink_identity_changes(
    tmp_path: Path,
) -> None:
    store = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    scope = _scope()
    state_root = store.materialize_mount(scope, _mount())
    link = state_root / "memory-link"
    link.symlink_to("first-target")

    before = store.build_view((scope,))
    link.unlink()
    link.symlink_to("second-target")
    after = store.build_view((scope,))

    assert before != after


@pytest.mark.parametrize("special_kind", ("fifo", "socket"))
def test_state_view_rejects_special_state_content_with_a_typed_violation(
    tmp_path: Path,
    special_kind: str,
) -> None:
    store = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    scope = _scope()
    state_root = store.materialize_mount(scope, _mount())
    special_path = state_root / special_kind
    unix_socket: socket.socket | None = None
    socket_directory: tempfile.TemporaryDirectory[str] | None = None
    if special_kind == "fifo":
        os.mkfifo(special_path)
    else:
        socket_directory = tempfile.TemporaryDirectory(prefix="aml-state-", dir="/tmp")
        bound_path = Path(socket_directory.name) / "socket"
        unix_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        unix_socket.bind(str(bound_path))
        os.replace(bound_path, special_path)

    try:
        with pytest.raises(MemoryStateContentViolation) as raised:
            store.build_view((scope,))
    finally:
        if unix_socket is not None:
            unix_socket.close()
        if socket_directory is not None:
            socket_directory.cleanup()

    assert raised.value.relative_path == PurePosixPath(special_kind)
    assert raised.value.content_kind == special_kind


def test_state_view_fails_closed_if_a_file_is_replaced_between_stat_and_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    scope = _scope()
    state_root = store.materialize_mount(scope, _mount())
    observed_path = state_root / "race.txt"
    replacement_path = state_root / "replacement.txt"
    observed_path.write_bytes(b"observed inode\n")
    replacement_path.write_bytes(b"replacement inode\n")
    real_open = os.open
    replacement_triggered = False

    def replace_before_open(
        path: os.PathLike[str] | str | int,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal replacement_triggered
        if path == "race.txt" and dir_fd is not None and not replacement_triggered:
            replacement_triggered = True
            os.replace(replacement_path, observed_path)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(state_store_module.os, "open", replace_before_open)

    with pytest.raises(MemoryStateStoreError, match="changed while it was being observed"):
        store.build_view((scope,))

    assert replacement_triggered


def test_empty_scope_is_created_and_has_a_stable_observation_hash(tmp_path: Path) -> None:
    store = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    scope = _scope()

    first = store.build_view((scope,))
    second = store.build_view((scope,))

    assert first == second
    assert first.scopes[0].content_sha256 is not None
    assert len(first.scopes[0].content_sha256 or "") == 64
    assert store.scope_root(scope).is_dir()


def test_store_rejects_scope_redefinition_and_mount_owner_change(tmp_path: Path) -> None:
    store = RunMemoryStateStore(tmp_path, benchmark_run_id="run-a")
    scope = _scope()
    store.materialize_mount(scope, _mount())

    with pytest.raises(MemoryStateStoreError, match="scope definition"):
        store.build_view(
            (
                MemoryStateScope(
                    scope_id=scope.scope_id,
                    relative_path=PurePosixPath("different-root"),
                    writable=True,
                ),
            )
        )

    with pytest.raises(MemoryStateStoreError, match="owner"):
        store.materialize_mount(
            scope,
            MemoryStateMount(
                contribution_id="repo-memory-mount",
                owner="different-owner",
                state_scope_id=scope.scope_id,
                mount_path=PurePosixPath("ai-wiki"),
            ),
        )


@pytest.mark.parametrize(
    "path",
    [
        PurePosixPath("/absolute"),
        PurePosixPath("../escape"),
        PurePosixPath("nested/../../escape"),
        PurePosixPath("."),
    ],
)
def test_memory_paths_must_be_strict_posix_relative_paths(path: PurePosixPath) -> None:
    with pytest.raises(ValueError, match="relative path"):
        DeterministicFile(relative_path=path, content=b"content")


@pytest.mark.parametrize("identifier", ["", "has space", "../escape", "owner/path", True])
def test_contribution_ids_and_owners_must_be_stable_identifiers(identifier: object) -> None:
    with pytest.raises(ValueError, match="contribution_id"):
        WorkspaceOverlay(
            contribution_id=identifier,  # type: ignore[arg-type]
            owner="owner",
            files=(DeterministicFile(PurePosixPath("index.md"), b"content"),),
        )

    with pytest.raises(ValueError, match="owner"):
        WorkspaceOverlay(
            contribution_id="overlay",
            owner=identifier,  # type: ignore[arg-type]
            files=(DeterministicFile(PurePosixPath("index.md"), b"content"),),
        )


def test_contribution_payloads_are_frozen_deterministic_bytes_not_host_paths_or_callables() -> None:
    with pytest.raises(ValueError, match="bytes"):
        DeterministicFile(
            relative_path=PurePosixPath("index.md"),
            content=Path("/host/home/credentials"),  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="initializer"):
        MemoryStateMount(
            contribution_id="state",
            owner="owner",
            state_scope_id="scope",
            mount_path=PurePosixPath(".memory"),
            initializer=lambda: b"dynamic",  # type: ignore[arg-type]
        )


def test_file_sets_reject_duplicate_and_parent_child_file_paths() -> None:
    duplicate = DeterministicFile(PurePosixPath("a.md"), b"one")
    with pytest.raises(ValueError, match="unique"):
        DeterministicFileInitializer(files=(duplicate, duplicate))

    with pytest.raises(ValueError, match="parent"):
        WorkspaceOverlay(
            contribution_id="overlay",
            owner="owner",
            files=(
                DeterministicFile(PurePosixPath("a"), b"file"),
                DeterministicFile(PurePosixPath("a/b"), b"nested"),
            ),
        )


def test_state_path_policy_rejects_duplicate_overlapping_and_ambiguous_paths() -> None:
    with pytest.raises(ValueError, match="tuple"):
        MemoryStatePathPolicy(  # type: ignore[arg-type]
            writable_files=[PurePosixPath("memory")],
            package_managed_readonly_paths=(),
        )
    with pytest.raises(ValueError, match="unique"):
        MemoryStatePathPolicy(
            writable_files=(PurePosixPath("memory"), PurePosixPath("memory")),
            package_managed_readonly_paths=(),
        )
    with pytest.raises(ValueError, match="overlap"):
        MemoryStatePathPolicy(
            writable_directories=(PurePosixPath("memory"),),
            package_managed_readonly_paths=(PurePosixPath("memory/_toolkit"),),
        )
    with pytest.raises(ValueError, match="comma"):
        MemoryStatePathPolicy(
            writable_files=(PurePosixPath("index.md,readonly"),),
        )


def test_setup_plan_rejects_initializer_outside_the_state_path_policy() -> None:
    scope = MemoryStateScope(
        scope_id="repo-memory",
        relative_path=PurePosixPath("repo-memory"),
        writable=True,
        path_policy=MemoryStatePathPolicy(
            writable_files=(PurePosixPath("index.md"),),
            package_managed_readonly_paths=(PurePosixPath("_toolkit"),),
        ),
    )
    mount = MemoryStateMount(
        contribution_id="repo-memory-mount",
        owner="mechanism",
        state_scope_id=scope.scope_id,
        mount_path=PurePosixPath("ai-wiki"),
        initializer=DeterministicFileInitializer(
            files=(
                DeterministicFile(PurePosixPath("index.md"), b"index\n"),
                DeterministicFile(
                    PurePosixPath("_toolkit/system.md"),
                    b"managed\n",
                ),
                DeterministicFile(PurePosixPath("undeclared.md"), b"unsafe\n"),
            )
        ),
    )

    with pytest.raises(ValueError, match="initializer.*path policy"):
        MemorySetupPlan(
            mechanism_id="mechanism",
            coding_task_id="task-1",
            contributions=(mount,),
            state_scopes=(scope,),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


def test_setup_plan_requires_initializer_content_for_each_package_managed_path() -> None:
    scope = MemoryStateScope(
        scope_id="repo-memory",
        relative_path=PurePosixPath("repo-memory"),
        writable=True,
        path_policy=MemoryStatePathPolicy(
            writable_files=(PurePosixPath("index.md"),),
            package_managed_readonly_paths=(PurePosixPath("_toolkit/system.md"),),
        ),
    )
    mount = MemoryStateMount(
        contribution_id="repo-memory-mount",
        owner="mechanism",
        state_scope_id=scope.scope_id,
        mount_path=PurePosixPath("ai-wiki"),
        initializer=DeterministicFileInitializer(
            files=(DeterministicFile(PurePosixPath("index.md"), b"index\n"),)
        ),
    )

    with pytest.raises(ValueError, match="package-managed.*initializer"):
        MemorySetupPlan(
            mechanism_id="mechanism",
            coding_task_id="task-1",
            contributions=(mount,),
            state_scopes=(scope,),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


def test_state_scope_and_view_validate_exact_types_hashes_and_unique_ids() -> None:
    with pytest.raises(ValueError, match="writable"):
        MemoryStateScope("scope", PurePosixPath("state"), writable=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="path_policy"):
        MemoryStateScope(
            "scope",
            PurePosixPath("state"),
            writable=True,
            path_policy=True,  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="readonly scope"):
        MemoryStateScope(
            "scope",
            PurePosixPath("state"),
            writable=False,
            path_policy=MemoryStatePathPolicy(
                writable_directories=(PurePosixPath("memory"),),
                package_managed_readonly_paths=(),
            ),
        )
    with pytest.raises(ValueError, match="content_sha256"):
        MemoryStateScopeView("scope", "ABC")
    with pytest.raises(ValueError, match="unique"):
        MemoryStateView(
            scopes=(
                MemoryStateScopeView("scope", "0" * 64),
                MemoryStateScopeView("scope", "1" * 64),
            )
        )


def test_contributions_expose_their_authoritative_integration_points() -> None:
    overlay = WorkspaceOverlay(
        contribution_id="overlay",
        owner="owner",
        files=(DeterministicFile(PurePosixPath("index.md"), b"content"),),
    )
    mount = _mount()

    assert overlay.integration_point is MemoryIntegrationPoint.WORKSPACE_ASSETS
    assert mount.integration_point is MemoryIntegrationPoint.DURABLE_STATE


def test_setup_plan_rejects_a_mount_without_its_declared_scope() -> None:
    with pytest.raises(ValueError, match="undeclared state scope"):
        MemorySetupPlan(
            mechanism_id="ai-wiki",
            coding_task_id="task-1",
            contributions=(_mount(),),
            state_scopes=(),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


def test_setup_plan_rejects_overlapping_state_roots_before_materialization() -> None:
    with pytest.raises(ValueError, match="overlap"):
        MemorySetupPlan(
            mechanism_id="ai-wiki",
            coding_task_id="task-1",
            contributions=(),
            state_scopes=(
                MemoryStateScope("parent", PurePosixPath("state"), True),
                MemoryStateScope("child", PurePosixPath("state/child"), True),
            ),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


@dataclass
class _MutableContribution:
    contribution_id: str = "mutable"
    integration_point: MemoryIntegrationPoint = MemoryIntegrationPoint.AGENT_SKILLS


@dataclass(frozen=True)
class _FrozenContributionWithMutablePayload:
    contribution_id: str = "nested-mutable"
    integration_point: MemoryIntegrationPoint = MemoryIntegrationPoint.AGENT_SKILLS
    payload: list[str] = field(default_factory=list)


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    (
        ({"mechanism_id": True}, "mechanism_id"),
        ({"coding_task_id": 1}, "coding_task_id"),
        ({"contributions": []}, "contributions"),
        ({"contributions": (_MutableContribution(),)}, "immutable"),
        (
            {"contributions": (_FrozenContributionWithMutablePayload(payload=["mutable"]),)},
            "immutable",
        ),
        ({"state_scopes": []}, "state_scopes"),
        ({"required_agent_capabilities": set()}, "required_agent_capabilities"),
        (
            {"required_agent_capabilities": frozenset({"durable_state"})},
            "required_agent_capabilities",
        ),
        ({"audit_policy": "declared_state_only"}, "audit_policy"),
    ),
)
def test_setup_plan_requires_exact_immutable_typed_declarations(
    overrides: dict[str, object],
    expected_error: str,
) -> None:
    values: dict[str, object] = {
        "mechanism_id": "mechanism",
        "coding_task_id": "task-1",
        "contributions": (),
        "state_scopes": (),
        "required_agent_capabilities": frozenset({AgentCapability.DURABLE_STATE}),
        "audit_policy": MemoryAuditPolicy.DECLARED_STATE_ONLY,
    }
    values.update(overrides)

    with pytest.raises(ValueError, match=expected_error):
        MemorySetupPlan(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("overlay_path", "mount_path"),
    (
        (PurePosixPath("memory"), PurePosixPath("memory")),
        (PurePosixPath("memory/index.md"), PurePosixPath("memory")),
        (PurePosixPath("memory"), PurePosixPath("memory/state")),
    ),
)
def test_setup_plan_rejects_workspace_overlay_and_state_mount_target_overlap(
    overlay_path: PurePosixPath,
    mount_path: PurePosixPath,
) -> None:
    overlay = WorkspaceOverlay(
        contribution_id="overlay",
        owner="mechanism",
        files=(DeterministicFile(overlay_path, b"content"),),
    )
    mount = MemoryStateMount(
        contribution_id="mount",
        owner="mechanism",
        state_scope_id="state",
        mount_path=mount_path,
    )

    with pytest.raises(ValueError, match="workspace contribution target paths must not overlap"):
        MemorySetupPlan(
            mechanism_id="mechanism",
            coding_task_id="task-1",
            contributions=(overlay, mount),
            state_scopes=(MemoryStateScope("state", PurePosixPath("state"), True),),
            required_agent_capabilities=frozenset({AgentCapability.DURABLE_STATE}),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


def test_setup_plan_rejects_overlapping_targets_from_separate_overlays() -> None:
    first = WorkspaceOverlay(
        contribution_id="first",
        owner="mechanism",
        files=(DeterministicFile(PurePosixPath("memory/index.md"), b"first"),),
    )
    second = WorkspaceOverlay(
        contribution_id="second",
        owner="mechanism",
        files=(DeterministicFile(PurePosixPath("memory"), b"second"),),
    )

    with pytest.raises(ValueError, match="workspace contribution target paths must not overlap"):
        MemorySetupPlan(
            mechanism_id="mechanism",
            coding_task_id="task-1",
            contributions=(first, second),
            state_scopes=(),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )
