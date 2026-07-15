"""Pinned default no-router AI Wiki memory profile."""

from __future__ import annotations

import hashlib
from importlib import resources
from pathlib import PurePosixPath
from types import ModuleType

from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import AgentInstructions, SkillBundle, ToolBundle
from agent_memory_lab.models.memory import (
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryAuditPolicy,
    MemoryMountTarget,
    MemorySetupContext,
    MemorySetupPlan,
    MemoryStateMount,
    MemoryStatePathPolicy,
    MemoryStateScope,
    WorkspaceOverlay,
)

AI_WIKI_COMMIT = "b6607b01140b095481a0aeaf733ae8553fea94e9"
AI_WIKI_VERSION = "0.1.40"
AI_WIKI_PROFILE = "default-no-router-v1"
AI_WIKI_HANDLE = "benchmark-agent"

_CONTENT_MODULE_SHA256 = "b788610fdcab6c6c082e50691c2c08fcc17fd3414f162c5c3c171c969cbc118a"
_REPO_STATE_SHA256 = "77c66aa288641dd6ced138bdf59b54aa24afe576972860af6ab8dda27134af47"
_HOME_STATE_SHA256 = "a980287afd44f636c7c8d7648296d7e111d9c5d628ad028465e14d597982c996"
_SKILL_BUNDLE_SHA256 = "824afef82406a93f675bc16f02fad46efa5054a2cdef4627c3363bd03cd6b5ba"
_SKILL_SOURCE_PREFIX = ".agents/skills/"
_PINNED_ASSET_PACKAGE = (
    "agent_memory_lab.implementations.memory_mechanisms.pinned_assets.ai_wiki_b6607b0"
)
_REPOSITORY_PACKAGE_MANAGED_PATHS = tuple(
    PurePosixPath(path)
    for path in (
        "_toolkit/index.md",
        "_toolkit/schema",
        "_toolkit/system.md",
        "_toolkit/workflows.md",
    )
)
_REPOSITORY_WRITABLE_FILES = tuple(
    PurePosixPath(path)
    for path in (
        "constraints.md",
        "decisions.md",
        "index.md",
        "workflows.md",
    )
)
_REPOSITORY_WRITABLE_DIRECTORIES = tuple(
    PurePosixPath(path)
    for path in (
        "conventions",
        "features",
        "memory",
        "metrics",
        "people",
        "problems",
        "review-patterns",
        "trails",
        "work",
        "_toolkit/metrics",
    )
)
_HOME_WRITABLE_FILES = (
    PurePosixPath("index.md"),
    PurePosixPath("preferences.md"),
)
_HOME_PACKAGE_MANAGED_PATHS = (PurePosixPath("_toolkit/system.md"),)


class AIWikiPinnedAssetError(RuntimeError):
    """Vendored AI Wiki materialization inputs no longer match their admitted pin."""


class AIWikiNoRouterMemory(MemoryMechanism):
    """Build one immutable no-router setup without reading host AI Wiki state."""

    mechanism_id = "ai_wiki_no_router@b6607b0-default-v1"

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        pinned_content = _load_verified_pinned_content()
        repository_files = _repository_state_files(pinned_content)
        home_files = _home_state_files(pinned_content)
        skill_files = _skill_files(pinned_content)
        _require_file_set_hash(repository_files, _REPO_STATE_SHA256, "repository state")
        _require_file_set_hash(home_files, _HOME_STATE_SHA256, "home state")
        _require_file_set_hash(skill_files, _SKILL_BUNDLE_SHA256, "skill bundle")
        owner = self.mechanism_id
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(
                MemoryStateMount(
                    contribution_id="ai-wiki-repository-state-mount",
                    owner=owner,
                    state_scope_id="ai-wiki-repository-state",
                    mount_path=PurePosixPath("ai-wiki"),
                    initializer=DeterministicFileInitializer(repository_files),
                    mount_target=MemoryMountTarget.WORKSPACE,
                ),
                MemoryStateMount(
                    contribution_id="ai-wiki-system-state-mount",
                    owner=owner,
                    state_scope_id="ai-wiki-system-state",
                    mount_path=PurePosixPath("ai-wiki/system"),
                    initializer=DeterministicFileInitializer(home_files),
                    mount_target=MemoryMountTarget.AGENT_HOME,
                ),
                WorkspaceOverlay(
                    contribution_id="ai-wiki-repository-identity",
                    owner=owner,
                    files=(
                        DeterministicFile(
                            relative_path=PurePosixPath(".env.aiwiki"),
                            content=(
                                b"AIWIKI_TOOLKIT_LOCAL_IDENTITY_VERSION=1\n"
                                b"AIWIKI_TOOLKIT_ACTOR_HANDLE=benchmark-agent\n"
                                b"AIWIKI_TOOLKIT_IDENTITY_SOURCE=agent-memory-lab\n"
                            ),
                        ),
                    ),
                ),
                AgentInstructions(
                    contribution_id="ai-wiki-no-router-instructions",
                    owner=owner,
                    managed_block_id="ai-wiki-no-router-workflow",
                    content=pinned_content.prompt_block_body(),
                ),
                SkillBundle(
                    contribution_id="ai-wiki-skills",
                    owner=owner,
                    files=skill_files,
                ),
                ToolBundle(
                    contribution_id="ai-wiki-local-tools",
                    owner=owner,
                    executable="aiwiki-toolkit",
                    version=AI_WIKI_VERSION,
                    source_revision=AI_WIKI_COMMIT,
                    allowed_subcommands=(
                        ("record-reuse",),
                        ("record-reuse-check",),
                    ),
                ),
            ),
            state_scopes=(
                MemoryStateScope(
                    scope_id="ai-wiki-repository-state",
                    relative_path=PurePosixPath("ai-wiki/repository"),
                    writable=True,
                    path_policy=MemoryStatePathPolicy(
                        writable_files=_REPOSITORY_WRITABLE_FILES,
                        writable_directories=_REPOSITORY_WRITABLE_DIRECTORIES,
                        package_managed_readonly_paths=(_REPOSITORY_PACKAGE_MANAGED_PATHS),
                    ),
                ),
                MemoryStateScope(
                    scope_id="ai-wiki-system-state",
                    relative_path=PurePosixPath("ai-wiki/system"),
                    writable=True,
                    path_policy=MemoryStatePathPolicy(
                        writable_files=_HOME_WRITABLE_FILES,
                        package_managed_readonly_paths=_HOME_PACKAGE_MANAGED_PATHS,
                    ),
                ),
            ),
            required_agent_capabilities=frozenset(
                {
                    AgentCapability.INSTRUCTIONS,
                    AgentCapability.SKILLS,
                    AgentCapability.TOOLS,
                    AgentCapability.DURABLE_STATE,
                }
            ),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


def _load_verified_pinned_content() -> ModuleType:
    content_path = (
        resources.files(_PINNED_ASSET_PACKAGE)
        .joinpath("src")
        .joinpath("ai_wiki_toolkit")
        .joinpath("content.py")
    )
    try:
        source = content_path.read_bytes()
    except OSError as error:
        raise AIWikiPinnedAssetError("pinned AI Wiki content module is unavailable") from error
    observed = hashlib.sha256(source).hexdigest()
    if observed != _CONTENT_MODULE_SHA256:
        raise AIWikiPinnedAssetError("pinned AI Wiki content module hash mismatch")
    module_name = f"{_PINNED_ASSET_PACKAGE}.verified_content"
    pinned_content = ModuleType(module_name)
    pinned_content.__package__ = _PINNED_ASSET_PACKAGE
    exec(compile(source, f"<{module_name}>", "exec"), pinned_content.__dict__)
    return pinned_content


def _repository_state_files(pinned_content: ModuleType) -> tuple[DeterministicFile, ...]:
    files = dict(pinned_content.repo_starter_files(AI_WIKI_HANDLE))
    files.update(
        {
            f"_toolkit/{path}": value
            for path, value in pinned_content.managed_repo_toolkit_files().items()
        }
    )
    return _deterministic_files(files)


def _home_state_files(pinned_content: ModuleType) -> tuple[DeterministicFile, ...]:
    files = dict(pinned_content.system_starter_files())
    files.update(
        {
            f"_toolkit/{path}": value
            for path, value in pinned_content.managed_home_toolkit_files().items()
        }
    )
    return _deterministic_files(files)


def _skill_files(pinned_content: ModuleType) -> tuple[DeterministicFile, ...]:
    source_files = pinned_content.repo_skill_starter_files()
    if any(not path.startswith(_SKILL_SOURCE_PREFIX) for path in source_files):
        raise AIWikiPinnedAssetError("AI Wiki skill path is outside the pinned skill root")
    files = {path.removeprefix(_SKILL_SOURCE_PREFIX): value for path, value in source_files.items()}
    return _deterministic_files(files)


def _deterministic_files(files: dict[str, str]) -> tuple[DeterministicFile, ...]:
    return tuple(
        DeterministicFile(PurePosixPath(path), content.encode("utf-8"))
        for path, content in sorted(files.items())
    )


def _require_file_set_hash(files: tuple[DeterministicFile, ...], expected: str, label: str) -> None:
    digest = hashlib.sha256()
    for file in files:
        digest.update(str(file.relative_path).encode("utf-8"))
        digest.update(b"\0")
        digest.update(file.content)
        digest.update(b"\0")
    if digest.hexdigest() != expected:
        raise AIWikiPinnedAssetError(f"pinned AI Wiki {label} hash mismatch")
