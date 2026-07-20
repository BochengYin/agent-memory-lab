"""Pinned full-loop pskoett self-improvement memory profile."""

from __future__ import annotations

import hashlib
import json
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import PurePosixPath
from typing import Any

from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import (
    AgentHook,
    AgentHookBundle,
    AgentHookEvent,
    AgentInstructions,
    LocalHookHandler,
    SkillBundle,
    ToolCategory,
)
from agent_memory_lab.models.hook_dispatch import HookEffectPolicy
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
)

SELF_IMPROVEMENT_COMMIT = "20e64cec1529d9c371fdcc20c751b7ef10b68af7"
SELF_IMPROVEMENT_TREE = "2e3f284e630e296b3b566a0f1803cf6c5fe4e5f3"
PRE_FLIGHT_CHECK_TREE = "a80878805cc02454675e062fb711d5f5c3db1815"
SELF_IMPROVEMENT_TRANSFORM_ID = "agent-memory-lab-full-hooks-v1"
SELF_IMPROVEMENT_TRANSFORM_SHA256 = (
    "ff49651f630885407b03b8a7ccdecd71ff833d08dd89f7e4e15a8702087a0de0"
)
SELF_IMPROVEMENT_FINAL_BUNDLE_SHA256 = (
    "d17a2f71b0f38d69b34ddb6c2a67bf339cd465d19cd6e4ff28edd4c0c91d1244"
)

_MANIFEST_SHA256 = "ed4412dc93c7af02a97a80d035da750fad37a3c9b40b95fc9c1f9bd6f47d8c07"
_LICENSE_SHA256 = "26b5a4335e2447a3cb9e3003fc86ed7913835490741acd2223274a9b226176ce"
_PINNED_ASSET_PACKAGE = (
    "agent_memory_lab.implementations.memory_mechanisms.pinned_assets."
    "pskoett_self_improvement_20e64cec"
)
_EMPTY_RELATIVE_PATH = PurePosixPath()
_REMOVED_SKILL_PATHS = (
    "skills/self-improvement/assets/SKILL-TEMPLATE.md",
    "skills/self-improvement/scripts/extract-skill.sh",
)
_PROMOTED_STATE_TEMPLATE = b"""# Promoted Guidance

Durable provider-neutral prevention rules promoted from repeated learnings.

Append concise rules only after the promotion threshold in the pinned
self-improvement skill is satisfied. Preserve prior rules unless a newer rule
explicitly supersedes them.
"""
_INSTRUCTIONS = """# Self-Improvement Loop

Before coding, read `.learnings/PROMOTED.md`. Also read relevant entries in `.learnings/`
for known corrections, errors, and project practices. Apply relevant prior guidance before
trying a new approach.

During the task, use the pinned self-improvement skill to record corrections,
knowledge gaps, recurring errors, best practices, and feature requests in the
declared `.learnings/` files. The hooks only surface reminders; you remain
responsible for deciding what to read and write.

When a pattern satisfies the pinned promotion threshold, append a concise,
provider-neutral prevention rule only to `.learnings/PROMOTED.md`. Do not put
promoted guidance in provider-specific or candidate-owned instruction files.
Creating new skill files is disabled in this profile.
"""
_FORBIDDEN_FINAL_SUBSTRINGS = (
    "claude.md",
    "agents.md",
    "soul.md",
    "tools.md",
    ".github/copilot-instructions.md",
    "copilot-instructions.md",
    "extract-skill.sh",
    "skill-template.md",
    "automatic skill extraction",
    "skill extraction",
    "promoted_to_skill",
    "skill-path",
    "extractable knowledge",
    "promote high-value learnings to skills",
    "gh skill install",
    "npx skills add",
    "clawd skill install",
    "create a skill from this solution",
    "create skill following agentskills.io spec",
    "publishing skills",
    "~/clawd/.learnings/promoted.md",
)


class SelfImprovementPinnedAssetError(RuntimeError):
    """Pinned source or deterministic adapter output no longer matches its admission."""


class SelfImprovementLoopMemory(MemoryMechanism):
    """Build the pinned capture, durable-state, retrieval, and full-hook profile."""

    mechanism_id = "pskoett_self_improvement_loop@20e64cec-full-hooks-v1"

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        skill_files = _load_transformed_skill_files()
        files_by_path = {file.relative_path: file.content for file in skill_files}
        state_files = (
            DeterministicFile(
                PurePosixPath("ERRORS.md"),
                files_by_path[PurePosixPath("self-improvement/assets/ERRORS.md")],
            ),
            DeterministicFile(
                PurePosixPath("FEATURE_REQUESTS.md"),
                files_by_path[PurePosixPath("self-improvement/assets/FEATURE_REQUESTS.md")],
            ),
            DeterministicFile(
                PurePosixPath("LEARNINGS.md"),
                files_by_path[PurePosixPath("self-improvement/assets/LEARNINGS.md")],
            ),
            DeterministicFile(
                PurePosixPath("PROMOTED.md"),
                _PROMOTED_STATE_TEMPLATE,
            ),
        )
        owner = self.mechanism_id
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(
                SkillBundle(
                    contribution_id="self-improvement-skills",
                    owner=owner,
                    files=skill_files,
                ),
                MemoryStateMount(
                    contribution_id="self-improvement-learnings-state-mount",
                    owner=owner,
                    state_scope_id="self-improvement-learnings-state",
                    mount_path=PurePosixPath(".learnings"),
                    initializer=DeterministicFileInitializer(state_files),
                    mount_target=MemoryMountTarget.WORKSPACE,
                ),
                AgentInstructions(
                    contribution_id="self-improvement-loop-instructions",
                    owner=owner,
                    managed_block_id="self-improvement-loop-workflow",
                    content=_INSTRUCTIONS,
                ),
                AgentHookBundle(
                    contribution_id="self-improvement-loop-hooks",
                    owner=owner,
                    hooks=_build_hooks(files_by_path),
                ),
            ),
            state_scopes=(
                MemoryStateScope(
                    scope_id="self-improvement-learnings-state",
                    relative_path=PurePosixPath("self-improvement/learnings"),
                    writable=True,
                    path_policy=MemoryStatePathPolicy(
                        writable_files=tuple(file.relative_path for file in state_files),
                    ),
                ),
            ),
            required_agent_capabilities=frozenset(
                {
                    AgentCapability.INSTRUCTIONS,
                    AgentCapability.SKILLS,
                    AgentCapability.HOOKS,
                    AgentCapability.DURABLE_STATE,
                }
            ),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


def _build_hooks(
    files_by_path: dict[PurePosixPath, bytes],
) -> tuple[AgentHook, ...]:
    return (
        AgentHook(
            hook_id="self-improvement-pre-flight",
            event=AgentHookEvent.SESSION_START,
            handler=LocalHookHandler(
                relative_path=PurePosixPath("self-improvement-loop-hooks/pre-flight.sh"),
                content=files_by_path[PurePosixPath("pre-flight-check/scripts/pre-flight.sh")],
                timeout_seconds=5,
                effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
            ),
        ),
        AgentHook(
            hook_id="self-improvement-activator",
            event=AgentHookEvent.USER_PROMPT_SUBMIT,
            handler=LocalHookHandler(
                relative_path=PurePosixPath("self-improvement-loop-hooks/activator.sh"),
                content=files_by_path[PurePosixPath("self-improvement/scripts/activator.sh")],
                timeout_seconds=5,
                effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
            ),
        ),
        AgentHook(
            hook_id="self-improvement-error-detector",
            event=AgentHookEvent.POST_TOOL_USE,
            tool_category=ToolCategory.SHELL_COMMAND,
            handler=LocalHookHandler(
                relative_path=PurePosixPath("self-improvement-loop-hooks/error-detector.sh"),
                content=files_by_path[PurePosixPath("self-improvement/scripts/error-detector.sh")],
                timeout_seconds=5,
                effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
            ),
        ),
    )


def _load_transformed_skill_files() -> tuple[DeterministicFile, ...]:
    _verify_license()
    manifest = _load_verified_json_asset("manifest.json", _MANIFEST_SHA256)
    transform = _load_verified_json_asset(
        "adapter-transform.json",
        SELF_IMPROVEMENT_TRANSFORM_SHA256,
    )
    _validate_manifest(manifest)
    _validate_transform(transform)
    transformed = _apply_transform(_load_verified_upstream_files(manifest), transform)
    skill_files = tuple(
        DeterministicFile(
            PurePosixPath(path).relative_to(PurePosixPath("skills")),
            content,
        )
        for path, content in sorted(transformed.items())
    )
    _require_file_set_hash(
        skill_files,
        SELF_IMPROVEMENT_FINAL_BUNDLE_SHA256,
        "final skill bundle",
    )
    _validate_final_bundle(skill_files)
    return skill_files


def _verify_license() -> None:
    try:
        content = resources.files(_PINNED_ASSET_PACKAGE).joinpath("LICENSE").read_bytes()
    except OSError as error:
        raise SelfImprovementPinnedAssetError("pinned license is unavailable") from error
    if hashlib.sha256(content).hexdigest() != _LICENSE_SHA256:
        raise SelfImprovementPinnedAssetError("pinned license hash mismatch")


def _load_verified_json_asset(name: str, expected_sha256: str) -> dict[str, Any]:
    try:
        content = resources.files(_PINNED_ASSET_PACKAGE).joinpath(name).read_bytes()
    except OSError as error:
        raise SelfImprovementPinnedAssetError("pinned metadata is unavailable") from error
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise SelfImprovementPinnedAssetError("pinned metadata hash mismatch")
    try:
        value = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SelfImprovementPinnedAssetError("pinned metadata is invalid") from error
    if not isinstance(value, dict):
        raise SelfImprovementPinnedAssetError("pinned metadata must be an object")
    return value


def _validate_manifest(manifest: dict[str, Any]) -> None:
    if (
        manifest.get("repository") != "pskoett/pskoett-ai-skills"
        or manifest.get("commit") != SELF_IMPROVEMENT_COMMIT
        or manifest.get("adapter_profile") != "full-hooks-v1"
        or manifest.get("upstream_trees")
        != {
            "skills/pre-flight-check": PRE_FLIGHT_CHECK_TREE,
            "skills/self-improvement": SELF_IMPROVEMENT_TREE,
        }
        or manifest.get("license") != "MIT"
        or manifest.get("license_sha256") != _LICENSE_SHA256
        or manifest.get("adapter_transform")
        != {
            "id": SELF_IMPROVEMENT_TRANSFORM_ID,
            "sha256": SELF_IMPROVEMENT_TRANSFORM_SHA256,
            "final_bundle_sha256": SELF_IMPROVEMENT_FINAL_BUNDLE_SHA256,
            "promotion_target": ".learnings/PROMOTED.md",
            "skill_extraction_enabled": False,
        }
    ):
        raise SelfImprovementPinnedAssetError("pinned manifest contract mismatch")


def _validate_transform(transform: dict[str, Any]) -> None:
    if (
        transform.get("id") != SELF_IMPROVEMENT_TRANSFORM_ID
        or transform.get("promotion_target") != ".learnings/PROMOTED.md"
        or tuple(transform.get("removed_paths", ())) != _REMOVED_SKILL_PATHS
    ):
        raise SelfImprovementPinnedAssetError("adapter transform contract mismatch")
    for name in (
        "insert_policy_after",
        "policy_markdown",
        "remove_lines_containing_casefold",
        "removed_sections",
        "replacements",
    ):
        if name not in transform:
            raise SelfImprovementPinnedAssetError("adapter transform is incomplete")


def _load_verified_upstream_files(manifest: dict[str, Any]) -> dict[str, bytes]:
    declared_hashes = manifest.get("upstream_files")
    if not isinstance(declared_hashes, dict) or any(
        not isinstance(path, str)
        or not isinstance(digest, str)
        or len(digest) != 64
        or any(character not in "0123456789abcdef" for character in digest)
        for path, digest in declared_hashes.items()
    ):
        raise SelfImprovementPinnedAssetError("upstream file manifest is invalid")
    upstream_root = resources.files(_PINNED_ASSET_PACKAGE).joinpath("upstream")
    observed_paths = tuple(sorted(_walk_resource_files(upstream_root)))
    if observed_paths != tuple(sorted(declared_hashes)):
        raise SelfImprovementPinnedAssetError("vendored upstream file set mismatch")
    files: dict[str, bytes] = {}
    for path in observed_paths:
        try:
            content = upstream_root.joinpath(*PurePosixPath(path).parts).read_bytes()
        except OSError as error:
            raise SelfImprovementPinnedAssetError(
                "vendored upstream file is unavailable"
            ) from error
        if hashlib.sha256(content).hexdigest() != declared_hashes[path]:
            raise SelfImprovementPinnedAssetError("vendored upstream file hash mismatch")
        files[path] = content
    return files


def _walk_resource_files(
    root: Traversable,
    prefix: PurePosixPath = _EMPTY_RELATIVE_PATH,
) -> list[str]:
    paths: list[str] = []
    try:
        children = tuple(root.iterdir())
    except OSError as error:
        raise SelfImprovementPinnedAssetError("vendored upstream tree is unavailable") from error
    for child in children:
        relative_path = prefix / child.name
        if child.is_dir():
            paths.extend(_walk_resource_files(child, relative_path))
        elif child.is_file():
            paths.append(str(relative_path))
        else:
            raise SelfImprovementPinnedAssetError("vendored upstream contains an invalid entry")
    return paths


def _apply_transform(
    upstream_files: dict[str, bytes],
    transform: dict[str, Any],
) -> dict[str, bytes]:
    transformed = dict(upstream_files)
    for path in transform["removed_paths"]:
        if transformed.pop(path, None) is None:
            raise SelfImprovementPinnedAssetError("adapter removal target is missing")

    decoded = {path: _decode_text(path, content) for path, content in transformed.items()}
    for section in transform["removed_sections"]:
        if not isinstance(section, dict):
            raise SelfImprovementPinnedAssetError("adapter section rule is invalid")
        path = section.get("path")
        if not isinstance(path, str) or path not in decoded:
            raise SelfImprovementPinnedAssetError("adapter section path is invalid")
        decoded[path] = _remove_section(
            decoded[path],
            start=section.get("start"),
            end=section.get("end"),
        )

    replacement_counts: dict[str, int] = {}
    for replacement in transform["replacements"]:
        if not isinstance(replacement, dict):
            raise SelfImprovementPinnedAssetError("adapter replacement rule is invalid")
        source = replacement.get("from")
        destination = replacement.get("to")
        if not isinstance(source, str) or not source or not isinstance(destination, str):
            raise SelfImprovementPinnedAssetError("adapter replacement value is invalid")
        replacement_counts[source] = 0
        for path, content in decoded.items():
            replacement_counts[source] += content.count(source)
            decoded[path] = content.replace(source, destination)
    if any(count == 0 for count in replacement_counts.values()):
        raise SelfImprovementPinnedAssetError("adapter replacement target is missing")

    line_filters = transform["remove_lines_containing_casefold"]
    if not isinstance(line_filters, list) or any(
        not isinstance(value, str) or not value for value in line_filters
    ):
        raise SelfImprovementPinnedAssetError("adapter line filter is invalid")
    folded_filters = tuple(value.casefold() for value in line_filters)
    for path, content in decoded.items():
        decoded[path] = "".join(
            line
            for line in content.splitlines(keepends=True)
            if not any(token in line.casefold() for token in folded_filters)
        )

    skill_path = "skills/self-improvement/SKILL.md"
    insertion_marker = transform["insert_policy_after"]
    policy = transform["policy_markdown"]
    if (
        not isinstance(insertion_marker, str)
        or not isinstance(policy, str)
        or decoded[skill_path].count(insertion_marker) != 1
    ):
        raise SelfImprovementPinnedAssetError("adapter policy insertion point is invalid")
    decoded[skill_path] = decoded[skill_path].replace(
        insertion_marker,
        insertion_marker + policy,
        1,
    )
    return {path: content.encode("utf-8") for path, content in decoded.items()}


def _decode_text(path: str, content: bytes) -> str:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise SelfImprovementPinnedAssetError(
            f"vendored upstream text is not UTF-8: {path}"
        ) from error


def _remove_section(content: str, *, start: object, end: object) -> str:
    if not isinstance(start, str) or not start or content.count(start) != 1:
        raise SelfImprovementPinnedAssetError("adapter section start is invalid")
    start_index = content.index(start)
    if end is None:
        return content[:start_index].rstrip() + "\n"
    if not isinstance(end, str) or not end:
        raise SelfImprovementPinnedAssetError("adapter section end is invalid")
    end_index = content.find(end, start_index + len(start))
    if end_index < 0:
        raise SelfImprovementPinnedAssetError("adapter section end is missing")
    return content[:start_index] + content[end_index:]


def _validate_final_bundle(files: tuple[DeterministicFile, ...]) -> None:
    paths = {str(file.relative_path) for file in files}
    if any(
        str(PurePosixPath(path).relative_to(PurePosixPath("skills"))) in paths
        for path in _REMOVED_SKILL_PATHS
    ):
        raise SelfImprovementPinnedAssetError("disabled extraction asset remained installed")
    combined = b"\n".join(file.content for file in files).decode("utf-8").casefold()
    if any(token in combined for token in _FORBIDDEN_FINAL_SUBSTRINGS):
        raise SelfImprovementPinnedAssetError("disabled adapter behavior remained installed")


def _file_set_sha256(files: tuple[DeterministicFile, ...]) -> str:
    digest = hashlib.sha256()
    for file in files:
        digest.update(str(file.relative_path).encode("utf-8"))
        digest.update(b"\0")
        digest.update(file.content)
        digest.update(b"\0")
    return digest.hexdigest()


def _require_file_set_hash(
    files: tuple[DeterministicFile, ...],
    expected: str,
    label: str,
) -> None:
    if _file_set_sha256(files) != expected:
        raise SelfImprovementPinnedAssetError(f"pinned {label} hash mismatch")
