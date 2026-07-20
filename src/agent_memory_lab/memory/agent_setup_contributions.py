"""Transactional staging for provider-rendered CodingAgent setup surfaces."""

from __future__ import annotations

import base64
import binascii
import errno
import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from agent_memory_lab._filesystem_safety import hash_regular_file as _hash_regular_file
from agent_memory_lab.execution.tool_mediator import (
    authoritative_tool_descriptor_json,
    build_authoritative_tool_descriptor,
)
from agent_memory_lab.memory.filesystem_contributions import (
    FilesystemContributionContext,
    FilesystemContributionError,
)
from agent_memory_lab.memory.setup_manager import (
    AppliedContributionResult,
    MemoryContributionApplier,
    MemoryContributionRemovalError,
    RemovedContribution,
)
from agent_memory_lab.models.agent_setup import (
    AgentHookBundle,
    AgentInstructions,
    ResolvedToolArtifact,
    SkillBundle,
    ToolBundle,
)
from agent_memory_lab.models.hook_dispatch import HookDispatchPolicy
from agent_memory_lab.models.memory import (
    ContributionCleanupDescriptor,
    ContributionRemovalRequest,
    MemoryCleanupAttribution,
    MemoryCleanupResourceKind,
    MemoryIntegrationPoint,
    PreparedContributionRecordEntry,
    validate_strict_relative_path,
)
from agent_memory_lab.models.tool_mediator import AuthoritativeToolDescriptor
from agent_memory_lab.workspace import (
    WorkspaceMutationError,
    WorkspaceOverlayBinding,
    WorkspaceOverlayPlan,
    WorkspacePreexistingFile,
    WorkspaceProtocolDivergence,
)

_INSTRUCTION_NAMESPACE = "agent-instructions"
_SKILL_NAMESPACE = "agent-skills"
_HOOK_NAMESPACE = "agent-hooks"
_TOOL_NAMESPACE = "agent-tools"


@dataclass(frozen=True)
class _StagedFile:
    relative_path: PurePosixPath
    target_path: PurePosixPath
    content: bytes
    content_sha256: str
    executable: bool


@dataclass(frozen=True)
class _AgentSetupManifest:
    kind: str
    staging_relative_root: PurePosixPath
    files: tuple[_StagedFile, ...]
    prior_target_states: tuple[tuple[PurePosixPath, str | None, int | None], ...]
    created_parent_paths: tuple[PurePosixPath, ...]
    resolution_evidence: dict[str, object]


class AgentInstructionsApplier(MemoryContributionApplier):
    """Bind a provider-rendered managed block without mutating repository content."""

    contribution_type = AgentInstructions
    integration_point = MemoryIntegrationPoint.AGENT_INSTRUCTIONS
    cleanup_resource_kind = MemoryCleanupResourceKind.MANAGED_BLOCK

    def prepare(
        self,
        contribution: AgentInstructions,
        context: FilesystemContributionContext,
    ) -> PreparedContributionRecordEntry:
        context = _require_context(context)
        renderer = context.agent_setup_renderer
        if renderer is None:
            raise FilesystemContributionError(
                "AgentInstructions require the selected Agent setup renderer"
            )
        rendered = renderer.render_instructions(contribution)
        target = context.candidate_source.joinpath(*rendered.target_path.parts)
        prior_content, prior_hash, prior_mode = _read_prior_regular_file(target)
        start_marker, end_marker = _managed_block_markers(rendered.content)
        if start_marker in prior_content or end_marker in prior_content:
            raise FilesystemContributionError(
                "managed instruction block identity already exists in repository content"
            )
        merged = _merge_instruction_content(prior_content, rendered.content)
        staged_file = _staged_file(
            relative_path=rendered.target_path,
            target_path=rendered.target_path,
            content=merged,
            executable=False,
        )
        manifest = _build_reserved_manifest(
            context,
            contribution_id=contribution.contribution_id,
            kind="agent_instructions",
            staging_relative_root=PurePosixPath(
                _INSTRUCTION_NAMESPACE,
                contribution.contribution_id,
            ),
            files=(staged_file,),
            prior_target_states=((rendered.target_path, prior_hash, prior_mode),),
            resolution_evidence={
                "managed_block_id": rendered.managed_block_id,
                "target_path": str(rendered.target_path),
            },
        )
        return PreparedContributionRecordEntry(
            contribution_id=contribution.contribution_id,
            integration_point=self.integration_point,
            owner=contribution.owner,
            cleanup_descriptor=ContributionCleanupDescriptor(
                contribution_id=contribution.contribution_id,
                integration_point=self.integration_point,
                resource_kind=self.cleanup_resource_kind,
                resource_id=_encode_manifest(manifest),
                owner=contribution.owner,
                prior_content_sha256=prior_hash,
            ),
        )

    def apply(
        self,
        prepared: PreparedContributionRecordEntry,
        context: FilesystemContributionContext,
    ) -> AppliedContributionResult:
        context = _require_context(context)
        manifest = _decode_manifest(prepared.cleanup_descriptor.resource_id)
        _require_manifest_identity(
            manifest,
            kind="agent_instructions",
            namespace=_INSTRUCTION_NAMESPACE,
            contribution_id=prepared.contribution_id,
        )
        staging_root = _create_staging_root(context, manifest.staging_relative_root)
        bindings = _materialize_files(
            context,
            contribution_id=prepared.contribution_id,
            staging_root=staging_root,
            files=manifest.files,
        )
        _install_workspace_bindings(
            context,
            contribution_id=prepared.contribution_id,
            manifest=manifest,
            bindings=bindings,
        )
        context._record_agent_setup_bindings(prepared.contribution_id, bindings)
        context._record_observation_surface(
            contribution_id=prepared.contribution_id,
            integration_point=self.integration_point,
            path=staging_root,
        )
        return AppliedContributionResult(
            contribution_id=prepared.contribution_id,
            applied_content_sha256=_hash_staged_file_set(manifest.files),
        )

    def remove(
        self,
        request: ContributionRemovalRequest,
        context: FilesystemContributionContext,
    ) -> RemovedContribution:
        context = _require_context(context)
        cleanup = request.cleanup_descriptor
        manifest = _decode_manifest(cleanup.resource_id)
        _require_manifest_identity(
            manifest,
            kind="agent_instructions",
            namespace=_INSTRUCTION_NAMESPACE,
            contribution_id=cleanup.contribution_id,
        )
        staging_root = context.task_surface_root.joinpath(*manifest.staging_relative_root.parts)
        _remove_staged_files(
            context,
            workspace_plan=_workspace_overlay_plan(
                context,
                contribution_id=cleanup.contribution_id,
                manifest=manifest,
            ),
            staging_root=staging_root,
            files=manifest.files,
            require_complete=request.was_applied,
        )
        context._forget_agent_setup_bindings(cleanup.contribution_id)
        return RemovedContribution(cleanup.contribution_id)


class SkillBundleApplier(MemoryContributionApplier):
    """Stage package-owned skills at the selected provider's project skill root."""

    contribution_type = SkillBundle
    integration_point = MemoryIntegrationPoint.AGENT_SKILLS
    cleanup_resource_kind = MemoryCleanupResourceKind.PATH

    def prepare(
        self,
        contribution: SkillBundle,
        context: FilesystemContributionContext,
    ) -> PreparedContributionRecordEntry:
        context = _require_context(context)
        renderer = context.agent_setup_renderer
        if renderer is None:
            raise FilesystemContributionError(
                "SkillBundle requires the selected Agent setup renderer"
            )
        try:
            rendered = renderer.render_skill_bundle(contribution)
        except ValueError as error:
            raise FilesystemContributionError(str(error)) from error
        files = tuple(
            _staged_absent_target_file(
                context,
                relative_path=file.relative_path,
                content=file.content,
                executable=False,
            )
            for file in rendered.files
        )
        prior_target_states = tuple((file.target_path, None, None) for file in files)
        manifest = _build_reserved_manifest(
            context,
            contribution_id=contribution.contribution_id,
            kind="skill_bundle",
            staging_relative_root=PurePosixPath(
                _SKILL_NAMESPACE,
                contribution.contribution_id,
            ),
            files=files,
            prior_target_states=prior_target_states,
            resolution_evidence={"provider_id": rendered.provider_id},
        )
        return _prepared_entry(
            contribution_id=contribution.contribution_id,
            owner=contribution.owner,
            integration_point=self.integration_point,
            resource_kind=self.cleanup_resource_kind,
            manifest=manifest,
        )

    def apply(
        self,
        prepared: PreparedContributionRecordEntry,
        context: FilesystemContributionContext,
    ) -> AppliedContributionResult:
        return _apply_file_manifest(
            prepared,
            context,
            kind="skill_bundle",
            namespace=_SKILL_NAMESPACE,
            integration_point=self.integration_point,
        )

    def remove(
        self,
        request: ContributionRemovalRequest,
        context: FilesystemContributionContext,
    ) -> RemovedContribution:
        return _remove_file_manifest(
            request,
            context,
            kind="skill_bundle",
            namespace=_SKILL_NAMESPACE,
        )


class AgentHookBundleApplier(MemoryContributionApplier):
    """Stage one fully rendered provider-native hook configuration and its handlers."""

    contribution_type = AgentHookBundle
    integration_point = MemoryIntegrationPoint.AGENT_NATIVE_HOOKS
    cleanup_resource_kind = MemoryCleanupResourceKind.PATH

    def prepare(
        self,
        contribution: AgentHookBundle,
        context: FilesystemContributionContext,
    ) -> PreparedContributionRecordEntry:
        context = _require_context(context)
        renderer = context.agent_setup_renderer
        if renderer is None:
            raise FilesystemContributionError(
                "AgentHookBundle requires the selected Agent setup renderer"
            )
        try:
            rendered = renderer.render_hook_bundle(contribution)
        except ValueError as error:
            raise FilesystemContributionError(str(error)) from error
        config_target = context.candidate_source.joinpath(*rendered.config_path.parts)
        prior_config, prior_config_hash, prior_config_mode = _read_prior_regular_file(config_target)
        complete_configuration = _merge_hook_configuration(
            prior_config,
            rendered.configuration,
        )
        files = [
            _staged_file(
                relative_path=rendered.config_path,
                target_path=rendered.config_path,
                content=complete_configuration,
                executable=False,
            )
        ]
        prior_targets: list[tuple[PurePosixPath, str | None, int | None]] = [
            (rendered.config_path, prior_config_hash, prior_config_mode)
        ]
        for handler in rendered.handler_files:
            files.append(
                _staged_absent_target_file(
                    context,
                    relative_path=handler.relative_path,
                    content=handler.content,
                    executable=True,
                )
            )
            prior_targets.append((handler.relative_path, None, None))
        manifest = _build_reserved_manifest(
            context,
            contribution_id=contribution.contribution_id,
            kind="agent_hook_bundle",
            staging_relative_root=PurePosixPath(
                _HOOK_NAMESPACE,
                contribution.contribution_id,
            ),
            files=tuple(files),
            prior_target_states=tuple(prior_targets),
            resolution_evidence={
                "native_hook_contract_version": rendered.native_hook_contract_version,
                "provider_id": rendered.provider_id,
                "relay_entrypoint": str(rendered.relay_entrypoint),
                "required_feature_flags": list(rendered.required_feature_flags),
                "resolved_hooks": [
                    {
                        "dispatch_policy": _hook_dispatch_policy_evidence(hook.dispatch_policy),
                        "handler_content_sha256": hook.handler_content_sha256,
                        "handler_path": str(hook.handler_path),
                        "hook_id": hook.hook_id,
                        "native_event": hook.native_event,
                        "native_matcher": hook.native_matcher,
                        "relay_command": list(hook.relay_command),
                        "timeout_seconds": hook.timeout_seconds,
                    }
                    for hook in rendered.resolved_hooks
                ],
            },
        )
        return _prepared_entry(
            contribution_id=contribution.contribution_id,
            owner=contribution.owner,
            integration_point=self.integration_point,
            resource_kind=self.cleanup_resource_kind,
            manifest=manifest,
            prior_content_sha256=prior_config_hash,
        )

    def apply(
        self,
        prepared: PreparedContributionRecordEntry,
        context: FilesystemContributionContext,
    ) -> AppliedContributionResult:
        return _apply_file_manifest(
            prepared,
            context,
            kind="agent_hook_bundle",
            namespace=_HOOK_NAMESPACE,
            integration_point=self.integration_point,
        )

    def remove(
        self,
        request: ContributionRemovalRequest,
        context: FilesystemContributionContext,
    ) -> RemovedContribution:
        return _remove_file_manifest(
            request,
            context,
            kind="agent_hook_bundle",
            namespace=_HOOK_NAMESPACE,
        )


class ToolBundleApplier(MemoryContributionApplier):
    """Record one exact image-provided tool surface, failing closed without evidence."""

    contribution_type = ToolBundle
    integration_point = MemoryIntegrationPoint.AGENT_TOOLS
    cleanup_resource_kind = MemoryCleanupResourceKind.PATH

    def prepare(
        self,
        contribution: ToolBundle,
        context: FilesystemContributionContext,
    ) -> PreparedContributionRecordEntry:
        context = _require_context(context)
        artifact = _resolve_exact_tool_artifact(contribution, context)
        authoritative_descriptor = resolve_authoritative_tool_descriptor(
            contribution,
            artifact,
        )
        target_path = PurePosixPath(
            ".agent-memory-lab/tool-declarations",
            f"{contribution.contribution_id}.json",
        )
        declaration = (
            json.dumps(
                {
                    "authoritative_descriptor": authoritative_tool_descriptor_json(
                        authoritative_descriptor
                    ),
                    "schema_version": 1,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        file = _staged_absent_target_file(
            context,
            relative_path=target_path,
            content=declaration,
            executable=False,
        )
        manifest = _build_reserved_manifest(
            context,
            contribution_id=contribution.contribution_id,
            kind="tool_bundle",
            staging_relative_root=PurePosixPath(
                _TOOL_NAMESPACE,
                contribution.contribution_id,
            ),
            files=(file,),
            prior_target_states=((target_path, None, None),),
            resolution_evidence={
                "authoritative_descriptor": authoritative_tool_descriptor_json(
                    authoritative_descriptor
                ),
            },
        )
        return _prepared_entry(
            contribution_id=contribution.contribution_id,
            owner=contribution.owner,
            integration_point=self.integration_point,
            resource_kind=self.cleanup_resource_kind,
            manifest=manifest,
            authoritative_tool_descriptor=authoritative_descriptor,
        )

    def apply(
        self,
        prepared: PreparedContributionRecordEntry,
        context: FilesystemContributionContext,
    ) -> AppliedContributionResult:
        return _apply_file_manifest(
            prepared,
            context,
            kind="tool_bundle",
            namespace=_TOOL_NAMESPACE,
            integration_point=self.integration_point,
        )

    def remove(
        self,
        request: ContributionRemovalRequest,
        context: FilesystemContributionContext,
    ) -> RemovedContribution:
        return _remove_file_manifest(
            request,
            context,
            kind="tool_bundle",
            namespace=_TOOL_NAMESPACE,
        )


def _build_reserved_manifest(
    context: FilesystemContributionContext,
    *,
    contribution_id: str,
    kind: str,
    staging_relative_root: PurePosixPath,
    files: tuple[_StagedFile, ...],
    prior_target_states: tuple[tuple[PurePosixPath, str | None, int | None], ...],
    resolution_evidence: dict[str, object],
) -> _AgentSetupManifest:
    if tuple(path for path, _, _ in prior_target_states) != tuple(
        file.target_path for file in files
    ):
        raise FilesystemContributionError(
            "agent setup prior target states must exactly match rendered targets"
        )
    preexisting_files = _workspace_preexisting_files(prior_target_states)
    try:
        workspace_plan = context.workspace_manager.prepare_workspace_overlay(
            contribution_id=contribution_id,
            target_paths=tuple(file.target_path for file in files),
            preexisting_files=preexisting_files,
        )
    except WorkspaceMutationError as error:
        raise FilesystemContributionError(str(error)) from error
    return _AgentSetupManifest(
        kind=kind,
        staging_relative_root=staging_relative_root,
        files=files,
        prior_target_states=prior_target_states,
        created_parent_paths=workspace_plan.created_parent_paths,
        resolution_evidence=resolution_evidence,
    )


def _workspace_overlay_plan(
    context: FilesystemContributionContext,
    *,
    contribution_id: str,
    manifest: _AgentSetupManifest,
) -> WorkspaceOverlayPlan:
    return _workspace_overlay_plan_for_task(
        contribution_id=contribution_id,
        task_position=context.task_position,
        manifest=manifest,
    )


def _workspace_overlay_plan_for_task(
    *,
    contribution_id: str,
    task_position: int,
    manifest: _AgentSetupManifest,
) -> WorkspaceOverlayPlan:
    return WorkspaceOverlayPlan(
        contribution_id=contribution_id,
        task_position=task_position,
        target_paths=tuple(file.target_path for file in manifest.files),
        created_parent_paths=manifest.created_parent_paths,
        preexisting_files=_workspace_preexisting_files(manifest.prior_target_states),
    )


def _workspace_preexisting_files(
    prior_target_states: tuple[tuple[PurePosixPath, str | None, int | None], ...],
) -> tuple[WorkspacePreexistingFile, ...]:
    if any(
        (content_hash is None) != (mode is None) for _, content_hash, mode in prior_target_states
    ):
        raise FilesystemContributionError(
            "agent setup prior target hash and mode must be recorded together"
        )
    return tuple(
        WorkspacePreexistingFile(
            target_path=path,
            content_sha256=content_hash,
            mode=mode,
        )
        for path, content_hash, mode in prior_target_states
        if content_hash is not None and mode is not None
    )


def recover_agent_setup_workspace_plan(
    cleanup: ContributionCleanupDescriptor,
    *,
    task_position: int,
) -> WorkspaceOverlayPlan:
    """Recover one agent setup target reservation from serialized WAL evidence."""

    if cleanup.integration_point not in (
        MemoryIntegrationPoint.AGENT_INSTRUCTIONS,
        MemoryIntegrationPoint.AGENT_SKILLS,
        MemoryIntegrationPoint.AGENT_TOOLS,
        MemoryIntegrationPoint.AGENT_NATIVE_HOOKS,
    ):
        raise FilesystemContributionError("cleanup descriptor is not an agent setup contribution")
    manifest = _decode_manifest(cleanup.resource_id)
    return _workspace_overlay_plan_for_task(
        contribution_id=cleanup.contribution_id,
        task_position=task_position,
        manifest=manifest,
    )


def _prepared_entry(
    *,
    contribution_id: str,
    owner: str,
    integration_point: MemoryIntegrationPoint,
    resource_kind: MemoryCleanupResourceKind,
    manifest: _AgentSetupManifest,
    prior_content_sha256: str | None = None,
    authoritative_tool_descriptor: AuthoritativeToolDescriptor | None = None,
) -> PreparedContributionRecordEntry:
    return PreparedContributionRecordEntry(
        contribution_id=contribution_id,
        integration_point=integration_point,
        owner=owner,
        cleanup_descriptor=ContributionCleanupDescriptor(
            contribution_id=contribution_id,
            integration_point=integration_point,
            resource_kind=resource_kind,
            resource_id=_encode_manifest(manifest),
            owner=owner,
            prior_content_sha256=prior_content_sha256,
        ),
        authoritative_tool_descriptor=authoritative_tool_descriptor,
    )


def _apply_file_manifest(
    prepared: PreparedContributionRecordEntry,
    context: FilesystemContributionContext,
    *,
    kind: str,
    namespace: str,
    integration_point: MemoryIntegrationPoint,
) -> AppliedContributionResult:
    context = _require_context(context)
    manifest = _decode_manifest(prepared.cleanup_descriptor.resource_id)
    _require_manifest_identity(
        manifest,
        kind=kind,
        namespace=namespace,
        contribution_id=prepared.contribution_id,
    )
    staging_root = _create_staging_root(context, manifest.staging_relative_root)
    bindings = _materialize_files(
        context,
        contribution_id=prepared.contribution_id,
        staging_root=staging_root,
        files=manifest.files,
    )
    _install_workspace_bindings(
        context,
        contribution_id=prepared.contribution_id,
        manifest=manifest,
        bindings=bindings,
    )
    context._record_agent_setup_bindings(prepared.contribution_id, bindings)
    context._record_observation_surface(
        contribution_id=prepared.contribution_id,
        integration_point=integration_point,
        path=staging_root,
    )
    return AppliedContributionResult(
        contribution_id=prepared.contribution_id,
        applied_content_sha256=_hash_staged_file_set(manifest.files),
    )


def _install_workspace_bindings(
    context: FilesystemContributionContext,
    *,
    contribution_id: str,
    manifest: _AgentSetupManifest,
    bindings: tuple[WorkspaceOverlayBinding, ...],
) -> None:
    try:
        context.workspace_manager.install_workspace_overlay(
            _workspace_overlay_plan(
                context,
                contribution_id=contribution_id,
                manifest=manifest,
            ),
            bindings=bindings,
        )
    except WorkspaceMutationError as error:
        raise FilesystemContributionError(str(error)) from error


def _remove_file_manifest(
    request: ContributionRemovalRequest,
    context: FilesystemContributionContext,
    *,
    kind: str,
    namespace: str,
) -> RemovedContribution:
    context = _require_context(context)
    cleanup = request.cleanup_descriptor
    manifest = _decode_manifest(cleanup.resource_id)
    _require_manifest_identity(
        manifest,
        kind=kind,
        namespace=namespace,
        contribution_id=cleanup.contribution_id,
    )
    staging_root = context.task_surface_root.joinpath(*manifest.staging_relative_root.parts)
    _remove_staged_files(
        context,
        workspace_plan=_workspace_overlay_plan(
            context,
            contribution_id=cleanup.contribution_id,
            manifest=manifest,
        ),
        staging_root=staging_root,
        files=manifest.files,
        require_complete=request.was_applied,
    )
    context._forget_agent_setup_bindings(cleanup.contribution_id)
    return RemovedContribution(cleanup.contribution_id)


def _require_context(context: object) -> FilesystemContributionContext:
    if not isinstance(context, FilesystemContributionContext):
        raise FilesystemContributionError(
            "agent setup contribution requires a FilesystemContributionContext"
        )
    return context


def _read_prior_regular_file(
    path: Path,
) -> tuple[bytes, str | None, int | None]:
    if not os.path.lexists(path):
        return b"", None, None
    try:
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise FilesystemContributionError(
                "agent setup target must be an absent path or regular file"
            )
        content = _read_regular_file(path, expected_metadata=metadata)
    except OSError as error:
        raise FilesystemContributionError("agent setup target could not be read") from error
    return (
        content,
        hashlib.sha256(content).hexdigest(),
        stat.S_IMODE(metadata.st_mode),
    )


def _staged_absent_target_file(
    context: FilesystemContributionContext,
    *,
    relative_path: PurePosixPath,
    content: bytes,
    executable: bool,
) -> _StagedFile:
    target = context.candidate_source.joinpath(*relative_path.parts)
    if os.path.lexists(target):
        raise FilesystemContributionError(
            f"agent setup refuses an existing owned target: {relative_path}"
        )
    return _staged_file(
        relative_path=relative_path,
        target_path=relative_path,
        content=content,
        executable=executable,
    )


def _merge_hook_configuration(prior: bytes, rendered: bytes) -> bytes:
    rendered_value = _load_unique_json_object(rendered, label="rendered hook configuration")
    if set(rendered_value) != {"hooks"} or not isinstance(rendered_value["hooks"], dict):
        raise FilesystemContributionError("rendered hook configuration has an invalid shape")
    if not prior:
        merged: dict[str, object] = {}
    else:
        merged = _load_unique_json_object(prior, label="existing hook configuration")
    existing_hooks = merged.get("hooks", {})
    if not isinstance(existing_hooks, dict):
        raise FilesystemContributionError("existing hook configuration hooks must be an object")
    merged_hooks = dict(existing_hooks)
    for event, registrations in rendered_value["hooks"].items():
        if not isinstance(event, str) or not isinstance(registrations, list):
            raise FilesystemContributionError("rendered hook registration is malformed")
        current = merged_hooks.get(event, [])
        if not isinstance(current, list):
            raise FilesystemContributionError("existing hook event registrations must be a list")
        merged_hooks[event] = [*current, *registrations]
    merged["hooks"] = merged_hooks
    return json.dumps(merged, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"


def _load_unique_json_object(raw: bytes, *, label: str) -> dict[str, object]:
    def unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        value = json.loads(
            raw,
            object_pairs_hook=unique_pairs,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise FilesystemContributionError(f"{label} must be strict JSON") from error
    if not isinstance(value, dict):
        raise FilesystemContributionError(f"{label} must be a JSON object")
    return value


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant is forbidden: {value}")


def _resolve_exact_tool_artifact(
    contribution: ToolBundle,
    context: FilesystemContributionContext,
) -> ResolvedToolArtifact:
    matching = _matching_tool_artifacts(
        contribution,
        context.verified_tool_artifacts,
    )
    if len(matching) != 1:
        raise FilesystemContributionError(
            "ToolBundle requires exact image-provided executable/version/revision evidence"
        )
    return matching[0]


def require_exact_tool_bundle_artifacts(
    contributions: tuple[object, ...],
    artifacts: tuple[ResolvedToolArtifact, ...],
) -> None:
    """Fail a production preflight before setup mutates any declared surface."""

    for contribution in contributions:
        if not isinstance(contribution, ToolBundle):
            continue
        matching = _matching_tool_artifacts(contribution, artifacts)
        if len(matching) != 1:
            raise FilesystemContributionError(
                "ToolBundle requires exact image-provided executable/version/revision evidence"
            )


def _matching_tool_artifacts(
    contribution: ToolBundle,
    artifacts: tuple[ResolvedToolArtifact, ...],
) -> tuple[ResolvedToolArtifact, ...]:
    return tuple(
        artifact
        for artifact in artifacts
        if artifact.executable == contribution.executable
        and artifact.version == contribution.version
        and artifact.source_revision == contribution.source_revision
    )


def resolve_authoritative_tool_descriptor(
    contribution: ToolBundle,
    artifact: ResolvedToolArtifact,
) -> AuthoritativeToolDescriptor:
    """Bind one ToolBundle to the exact artifact admitted with its Agent image."""

    if type(contribution) is not ToolBundle:
        raise TypeError("contribution must be a ToolBundle")
    if type(artifact) is not ResolvedToolArtifact:
        raise TypeError("artifact must be a ResolvedToolArtifact")
    if artifact not in _matching_tool_artifacts(contribution, (artifact,)):
        raise FilesystemContributionError(
            "ToolBundle requires exact image-provided executable/version/revision evidence"
        )
    return build_authoritative_tool_descriptor(
        contribution_id=contribution.contribution_id,
        public_executable=contribution.executable,
        artifact_evidence_id=artifact.evidence_id,
        artifact_version=artifact.version,
        artifact_source_revision=artifact.source_revision,
        artifact_path=artifact.container_path,
        artifact_content_sha256=artifact.content_sha256,
        allowed_subcommands=contribution.allowed_subcommands,
    )


def _hook_dispatch_policy_evidence(policy: HookDispatchPolicy) -> dict[str, object]:
    evidence = policy.cadence_effect_evidence
    return {
        "cadence_effect_evidence": (
            None
            if evidence is None
            else {
                "content_sha256": evidence.content_sha256,
                "evidence_id": evidence.evidence_id,
                "native_hook_contract_version": evidence.native_hook_contract_version,
                "provider_id": evidence.provider_id,
            }
        ),
        "deduplication_policy": policy.deduplication_policy.value,
        "effect_policy": policy.effect_policy.value,
        "formal_admission_ready": policy.formal_admission_ready,
        "identity_source": policy.identity_source.value,
        "provider_exactly_once_claimed": policy.provider_exactly_once_claimed,
    }


def _managed_block_markers(rendered: bytes) -> tuple[bytes, bytes]:
    lines = rendered.splitlines(keepends=True)
    if len(lines) < 2 or not lines[0].startswith(b"<!-- agent-memory-lab:"):
        raise FilesystemContributionError("rendered managed instruction block is malformed")
    if not lines[0].rstrip().endswith(b":start -->"):
        raise FilesystemContributionError("rendered managed instruction start marker is malformed")
    if not lines[-1].rstrip().endswith(b":end -->"):
        raise FilesystemContributionError("rendered managed instruction end marker is malformed")
    return lines[0].rstrip(b"\r\n"), lines[-1].rstrip(b"\r\n")


def _merge_instruction_content(prior: bytes, managed_block: bytes) -> bytes:
    if not prior:
        return managed_block
    if prior.endswith(b"\n\n"):
        separator = b""
    elif prior.endswith(b"\n"):
        separator = b"\n"
    else:
        separator = b"\n\n"
    return prior + separator + managed_block


def _staged_file(
    *,
    relative_path: PurePosixPath,
    target_path: PurePosixPath,
    content: bytes,
    executable: bool,
) -> _StagedFile:
    return _StagedFile(
        relative_path=relative_path,
        target_path=target_path,
        content=content,
        content_sha256=hashlib.sha256(content).hexdigest(),
        executable=executable,
    )


def _create_staging_root(
    context: FilesystemContributionContext,
    relative_root: PurePosixPath,
) -> Path:
    root_parent = context.task_surface_root.parent
    root_parent.mkdir(parents=True, exist_ok=True)
    if not context.task_surface_root.exists():
        context.task_surface_root.mkdir()
        _fsync_directory(root_parent)
    elif context.task_surface_root.is_symlink() or not context.task_surface_root.is_dir():
        raise FilesystemContributionError("task surface root must remain a real directory")
    current = context.task_surface_root
    for index, part in enumerate(relative_root.parts):
        current /= part
        if os.path.lexists(current):
            if (
                index == len(relative_root.parts) - 1
                or current.is_symlink()
                or not current.is_dir()
            ):
                raise FilesystemContributionError("agent setup staging root already exists")
            continue
        current.mkdir()
        _fsync_directory(current.parent)
    return current


def _materialize_files(
    context: FilesystemContributionContext,
    *,
    contribution_id: str,
    staging_root: Path,
    files: tuple[_StagedFile, ...],
) -> tuple[WorkspaceOverlayBinding, ...]:
    bindings: list[WorkspaceOverlayBinding] = []
    for file in files:
        destination = staging_root.joinpath(*file.relative_path.parts)
        _create_directories(destination.parent, stop_at=staging_root)
        _write_new_file(
            destination,
            file.content,
            mode=0o555 if file.executable else 0o444,
        )
        bindings.append(
            WorkspaceOverlayBinding(
                contribution_id=contribution_id,
                source_path=destination,
                workspace_relative_target=file.target_path,
                content_sha256=file.content_sha256,
                source_mode=0o555 if file.executable else 0o444,
            )
        )
    return tuple(bindings)


def _create_directories(directory: Path, *, stop_at: Path) -> None:
    try:
        relative = directory.relative_to(stop_at)
    except ValueError as error:
        raise FilesystemContributionError("agent setup staging path escaped its root") from error
    current = stop_at
    for part in relative.parts:
        current /= part
        if os.path.lexists(current):
            if current.is_symlink() or not current.is_dir():
                raise FilesystemContributionError(
                    "agent setup staging parent must be a real directory"
                )
            continue
        current.mkdir()
        _fsync_directory(current.parent)


def _write_new_file(destination: Path, content: bytes, *, mode: int) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(destination, flags, mode)
    except OSError as error:
        raise FilesystemContributionError(
            "agent setup staging file could not be created"
        ) from error
    try:
        view = memoryview(content)
        while view:
            written = os.write(descriptor, view)
            view = view[written:]
        os.fchmod(descriptor, mode)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    _fsync_directory(destination.parent)


def _remove_staged_files(
    context: FilesystemContributionContext,
    *,
    workspace_plan: WorkspaceOverlayPlan,
    staging_root: Path,
    files: tuple[_StagedFile, ...],
    require_complete: bool,
) -> None:
    staging_root_present = os.path.lexists(staging_root)
    expected_files = {staging_root.joinpath(*file.relative_path.parts): file for file in files}
    directories = {staging_root}
    present_sources: list[Path] = []
    if require_complete and not staging_root_present:
        raise _protocol_divergence("applied agent setup staging root disappeared")
    if staging_root_present:
        if staging_root.is_symlink() or not staging_root.is_dir():
            raise _protocol_divergence("agent setup staging root changed type")
        for source, file in expected_files.items():
            current = source.parent
            while current != staging_root:
                directories.add(current)
                current = current.parent
            if not os.path.lexists(source):
                if require_complete:
                    raise _protocol_divergence(
                        f"applied agent setup staging file disappeared: " f"{file.relative_path}"
                    )
                continue
            try:
                metadata = source.lstat()
            except OSError as error:
                raise _protocol_divergence("agent setup staging file became unavailable") from error
            expected_mode = 0o555 if file.executable else 0o444
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
                raise _protocol_divergence(
                    f"agent setup staging file changed: {file.relative_path}"
                )
            actual_mode = stat.S_IMODE(metadata.st_mode)
            if require_complete:
                if actual_mode != expected_mode:
                    raise _protocol_divergence(
                        f"agent setup staging file changed: {file.relative_path}"
                    )
                try:
                    actual_hash = _hash_regular_file(source)
                except OSError as error:
                    raise _protocol_divergence(
                        "agent setup staging file became unavailable"
                    ) from error
                if actual_hash != file.content_sha256:
                    raise _protocol_divergence(
                        f"agent setup staging file changed: {file.relative_path}"
                    )
            elif actual_mode & ~expected_mode:
                raise _protocol_divergence(
                    f"prepared agent setup staging file has unsafe permissions: "
                    f"{file.relative_path}"
                )
            present_sources.append(source)
        _reject_unexpected_paths(staging_root, expected_files, directories)
    try:
        context.workspace_manager.remove_workspace_overlay(
            workspace_plan,
            was_applied=require_complete,
        )
    except WorkspaceProtocolDivergence as error:
        raise _protocol_divergence(str(error)) from error
    except WorkspaceMutationError as error:
        raise MemoryContributionRemovalError(
            str(error),
            attribution=MemoryCleanupAttribution.HARNESS,
        ) from error
    if not staging_root_present:
        _remove_empty_shared_staging_parents(context, staging_root)
        return
    for source in present_sources:
        try:
            source.unlink()
        except OSError as error:
            raise _protocol_divergence("agent setup staging file could not be removed") from error
        _fsync_directory(source.parent)
    for directory in sorted(directories, key=lambda item: len(item.parts), reverse=True):
        if not os.path.lexists(directory):
            continue
        try:
            directory.rmdir()
        except OSError as error:
            raise _protocol_divergence(
                "agent setup staging root contains an unexpected path"
            ) from error
        _fsync_directory(directory.parent)
    _remove_empty_shared_staging_parents(context, staging_root)


def _remove_empty_shared_staging_parents(
    context: FilesystemContributionContext,
    staging_root: Path,
) -> None:
    for shared_parent in (staging_root.parent, context.task_surface_root):
        if not os.path.lexists(shared_parent):
            continue
        try:
            shared_parent.rmdir()
        except OSError as error:
            if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                continue
            raise _protocol_divergence(
                "agent setup shared staging root could not be removed"
            ) from error
        _fsync_directory(shared_parent.parent)


def _reject_unexpected_paths(
    staging_root: Path,
    expected_files: dict[Path, _StagedFile],
    expected_directories: set[Path],
) -> None:
    pending = [staging_root]
    while pending:
        directory = pending.pop()
        try:
            entries = tuple(os.scandir(directory))
        except OSError as error:
            raise _protocol_divergence("agent setup staging tree could not be observed") from error
        for entry in entries:
            path = Path(entry.path)
            if entry.is_symlink():
                raise _protocol_divergence("agent setup staging path changed type")
            if entry.is_dir(follow_symlinks=False):
                if path not in expected_directories:
                    raise _protocol_divergence(
                        "agent setup staging tree contains an unexpected directory"
                    )
                pending.append(path)
            elif path not in expected_files:
                raise _protocol_divergence("agent setup staging tree contains an unexpected file")


def _read_regular_file(
    path: Path,
    *,
    expected_metadata: os.stat_result,
) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        opened_metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened_metadata.st_mode)
            or opened_metadata.st_dev != expected_metadata.st_dev
            or opened_metadata.st_ino != expected_metadata.st_ino
            or stat.S_IMODE(opened_metadata.st_mode) != stat.S_IMODE(expected_metadata.st_mode)
        ):
            raise OSError("read source identity changed before open")
        chunks: list[bytes] = []
        while chunk := os.read(descriptor, 1024 * 1024):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _hash_staged_file_set(files: tuple[_StagedFile, ...]) -> str:
    digest = hashlib.sha256(b"agent-memory-lab:agent-setup-files:v1\0")
    for file in sorted(files, key=lambda item: os.fsencode(str(item.target_path))):
        path = os.fsencode(str(file.target_path))
        digest.update(len(path).to_bytes(8, "big"))
        digest.update(path)
        digest.update(bytes((file.executable,)))
        digest.update(len(file.content).to_bytes(8, "big"))
        digest.update(file.content)
    return digest.hexdigest()


def _encode_manifest(manifest: _AgentSetupManifest) -> str:
    payload = {
        "files": [
            {
                "content": base64.b64encode(file.content).decode("ascii"),
                "content_sha256": file.content_sha256,
                "executable": file.executable,
                "relative_path": str(file.relative_path),
                "target_path": str(file.target_path),
            }
            for file in manifest.files
        ],
        "created_parent_paths": [str(path) for path in manifest.created_parent_paths],
        "kind": manifest.kind,
        "prior_targets": [
            {
                "content_sha256": content_hash,
                "mode": mode,
                "path": str(path),
            }
            for path, content_hash, mode in manifest.prior_target_states
        ],
        "resolution_evidence": manifest.resolution_evidence,
        "staging_root": str(manifest.staging_relative_root),
        "version": 1,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(encoded).decode("ascii")


def _decode_manifest(resource_id: str) -> _AgentSetupManifest:
    try:
        raw = base64.b64decode(resource_id, altchars=b"-_", validate=True)
        payload = _load_unique_json_object(
            raw,
            label="agent setup cleanup descriptor",
        )
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise FilesystemContributionError("agent setup cleanup descriptor is malformed") from error
    if not isinstance(payload, dict) or set(payload) != {
        "created_parent_paths",
        "files",
        "kind",
        "prior_targets",
        "resolution_evidence",
        "staging_root",
        "version",
    }:
        raise FilesystemContributionError("agent setup cleanup descriptor is malformed")
    if payload["version"] != 1 or not isinstance(payload["kind"], str):
        raise FilesystemContributionError("agent setup cleanup descriptor version is invalid")
    files = tuple(_decode_file(value) for value in _require_list(payload["files"]))
    if not files:
        raise FilesystemContributionError("agent setup cleanup descriptor has no files")
    prior_targets = tuple(
        _decode_prior_target(value) for value in _require_list(payload["prior_targets"])
    )
    created_parent_paths = tuple(
        _parse_path(value) for value in _require_list(payload["created_parent_paths"])
    )
    relative_paths = tuple(file.relative_path for file in files)
    target_paths = tuple(file.target_path for file in files)
    prior_paths = tuple(path for path, _, _ in prior_targets)
    if (
        len(relative_paths) != len(set(relative_paths))
        or len(target_paths) != len(set(target_paths))
        or prior_paths != target_paths
        or len(created_parent_paths) != len(set(created_parent_paths))
        or any(
            not any(parent != target and parent in target.parents for target in target_paths)
            for parent in created_parent_paths
        )
        or any(
            first == second or first in second.parents or second in first.parents
            for index, first in enumerate(relative_paths)
            for second in relative_paths[index + 1 :]
        )
        or any(
            first == second or first in second.parents or second in first.parents
            for index, first in enumerate(target_paths)
            for second in target_paths[index + 1 :]
        )
    ):
        raise FilesystemContributionError("agent setup file paths are inconsistent")
    evidence = payload["resolution_evidence"]
    if not isinstance(evidence, dict):
        raise FilesystemContributionError("agent setup resolution evidence is malformed")
    return _AgentSetupManifest(
        kind=payload["kind"],
        staging_relative_root=_parse_path(payload["staging_root"]),
        files=files,
        prior_target_states=prior_targets,
        created_parent_paths=created_parent_paths,
        resolution_evidence=evidence,
    )


def _decode_file(value: object) -> _StagedFile:
    if not isinstance(value, dict) or set(value) != {
        "content",
        "content_sha256",
        "executable",
        "relative_path",
        "target_path",
    }:
        raise FilesystemContributionError("agent setup file descriptor is malformed")
    try:
        content = base64.b64decode(value["content"], validate=True)
    except (binascii.Error, TypeError) as error:
        raise FilesystemContributionError("agent setup file content is malformed") from error
    content_hash = value["content_sha256"]
    if (
        not isinstance(content_hash, str)
        or content_hash != hashlib.sha256(content).hexdigest()
        or type(value["executable"]) is not bool
    ):
        raise FilesystemContributionError("agent setup file hash or mode is invalid")
    return _StagedFile(
        relative_path=_parse_path(value["relative_path"]),
        target_path=_parse_path(value["target_path"]),
        content=content,
        content_sha256=content_hash,
        executable=value["executable"],
    )


def _decode_prior_target(
    value: object,
) -> tuple[PurePosixPath, str | None, int | None]:
    if not isinstance(value, dict) or set(value) != {
        "content_sha256",
        "mode",
        "path",
    }:
        raise FilesystemContributionError("agent setup prior target is malformed")
    content_hash = value["content_sha256"]
    mode = value["mode"]
    if content_hash is not None and (
        not isinstance(content_hash, str)
        or len(content_hash) != 64
        or any(character not in "0123456789abcdef" for character in content_hash)
    ):
        raise FilesystemContributionError("agent setup prior target hash is invalid")
    if (content_hash is None) != (mode is None) or (
        mode is not None
        and (isinstance(mode, bool) or not isinstance(mode, int) or mode < 0 or mode > 0o7777)
    ):
        raise FilesystemContributionError("agent setup prior target mode is invalid")
    return _parse_path(value["path"]), content_hash, mode


def _require_list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise FilesystemContributionError("agent setup cleanup descriptor list is malformed")
    return value


def _parse_path(value: object) -> PurePosixPath:
    if not isinstance(value, str):
        raise FilesystemContributionError("agent setup cleanup path must be text")
    path = PurePosixPath(value)
    try:
        validate_strict_relative_path("agent setup cleanup path", path)
    except ValueError as error:
        raise FilesystemContributionError(str(error)) from error
    return path


def _require_manifest_identity(
    manifest: _AgentSetupManifest,
    *,
    kind: str,
    namespace: str,
    contribution_id: str,
) -> None:
    if manifest.kind != kind or manifest.staging_relative_root != PurePosixPath(
        namespace,
        contribution_id,
    ):
        raise FilesystemContributionError("agent setup cleanup identity is inconsistent")


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _protocol_divergence(reason: str) -> MemoryContributionRemovalError:
    return MemoryContributionRemovalError(
        reason,
        attribution=MemoryCleanupAttribution.PROTOCOL_DIVERGENCE,
    )
