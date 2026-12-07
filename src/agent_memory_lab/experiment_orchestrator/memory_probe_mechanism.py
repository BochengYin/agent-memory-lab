"""A single declared capture file, with no implicit memory retrieval or prompts.

Use a fresh run-owned state store for every source episode. The file is present
but empty so the Docker binding can make just that file writable while the
surrounding state root and captured candidate remain read-only. The same-source
capture phase writes it in place after evaluator success. The caller admits it
with ``read_success_capture`` and freezes a separate ``SourceValidatedMemory``.
Target runs use their independently assigned prompt; they do not mount this
mutable source-capture store.
"""

import os
from pathlib import Path, PurePosixPath

from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.memory import (
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryAuditPolicy,
    MemorySetupContext,
    MemorySetupPlan,
    MemoryStateMount,
    MemoryStatePathPolicy,
    MemoryStateScope,
)

CAPTURE_MEMORY_SCOPE_ID = "memory-probe-capture"
CAPTURE_RELATIVE_PATH = PurePosixPath("capture.json")
CAPTURE_STATE_RELATIVE_PATH = PurePosixPath("memory-probe")
CAPTURE_WORKSPACE_PATH = PurePosixPath("memory-probe/capture.json")
PROBE_SANDBOX_PROTECTED_DIRECTORIES = (".git", ".codex", ".agents")
PROBE_SANDBOX_PROTECTED_DIRECTORIES_CODEX_01591 = (
    *PROBE_SANDBOX_PROTECTED_DIRECTORIES, ".aws",
)


def prepare_probe_sandbox_directories(
    candidate: Path, *, codex_cli_version: str | None = None,
) -> tuple[str, ...]:
    """Create empty Codex protected directories before freezing a probe candidate.

    The frozen CLI's workspace-write sandbox needs these mount targets even when
    it will execute against a read-only candidate. If one is absent, bubblewrap
    tries to create it after read-only mounting and fails before the tool starts.
    Existing real directories and their contents are retained. Files or symlinks
    are refused rather than replaced. Version0.159.1 also protects .aws: an exact
    image77 provider-free sandbox probe requires that existing mount target on a
    read-only candidate. The default retains the historical three directories.
    This prepares empty mount targets, not a grant to change code during capture.
    """
    if codex_cli_version is None:
        protected = PROBE_SANDBOX_PROTECTED_DIRECTORIES
    elif type(codex_cli_version) is str and codex_cli_version == "0.159.1":
        protected = PROBE_SANDBOX_PROTECTED_DIRECTORIES_CODEX_01591
    else:
        raise ValueError("unsupported probe Codex CLI sandbox version")
    if not isinstance(candidate, Path) or not candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError("probe candidate must be an absolute path without traversal")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        parent_fd = os.open(candidate, flags)
    except OSError as exc:
        raise ValueError("probe candidate must be an existing real directory") from exc
    try:
        missing = []
        # Validate all existing targets before creating any new directory.
        for name in protected:
            try:
                child_fd = os.open(name, flags, dir_fd=parent_fd)
            except FileNotFoundError:
                missing.append(name)
            else:
                os.close(child_fd)
        created = []
        for name in missing:
            try:
                os.mkdir(name, mode=0o755, dir_fd=parent_fd)
                created.append(name)
            except FileExistsError:
                pass
            # Reject a conflicting symlink/file if the namespace changed during preparation.
            child_fd = os.open(name, flags, dir_fd=parent_fd)
            os.close(child_fd)
        if created:
            os.fsync(parent_fd)
        return tuple(created)
    except OSError as exc:
        raise ValueError("probe sandbox mount targets must be real directories") from exc
    finally:
        os.close(parent_fd)


class MemoryProbeCaptureMechanism(MemoryMechanism):
    """Declare one bounded admission surface; schema validation is caller-owned."""

    mechanism_id = "memory-probe-capture-v1"

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        scope = MemoryStateScope(
            scope_id=CAPTURE_MEMORY_SCOPE_ID,
            relative_path=CAPTURE_STATE_RELATIVE_PATH,
            writable=True,
            path_policy=MemoryStatePathPolicy(writable_files=(CAPTURE_RELATIVE_PATH,)),
        )
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(
                MemoryStateMount(
                    contribution_id="memory-probe-capture-mount",
                    owner=self.mechanism_id,
                    state_scope_id=scope.scope_id,
                    mount_path=CAPTURE_WORKSPACE_PATH.parent,
                    initializer=DeterministicFileInitializer(
                        files=(DeterministicFile(CAPTURE_RELATIVE_PATH, b""),)
                    ),
                ),
            ),
            state_scopes=(scope,),
            required_agent_capabilities=frozenset({AgentCapability.DURABLE_STATE}),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )
