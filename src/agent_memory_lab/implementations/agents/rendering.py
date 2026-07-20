"""Shared deterministic rendering used by concrete CodingAgent adapters."""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping
from pathlib import PurePosixPath
from urllib.parse import quote

from agent_memory_lab.interfaces.agent_setup_renderer import AgentSetupRenderError
from agent_memory_lab.models.agent_setup import (
    AgentHookBundle,
    AgentHookEvent,
    AgentInstructions,
    RenderedAgentHookBundle,
    RenderedAgentInstructions,
    RenderedSkillBundle,
    ResolvedAgentHook,
    SkillBundle,
    ToolCategory,
)
from agent_memory_lab.models.hook_dispatch import (
    HOOK_DISPATCH_RELAY_ENTRYPOINT,
    HookCadenceEffectEvidence,
    HookDispatchAdmissionError,
    resolve_hook_dispatch_policy,
)
from agent_memory_lab.models.memory import DeterministicFile


def render_skill_bundle(
    contribution: SkillBundle,
    *,
    provider_id: str,
    skill_root: PurePosixPath,
) -> RenderedSkillBundle:
    """Resolve every declared skill file beneath one provider-owned project root."""

    return RenderedSkillBundle(
        contribution_id=contribution.contribution_id,
        owner=contribution.owner,
        provider_id=provider_id,
        files=tuple(
            DeterministicFile(skill_root / file.relative_path, file.content)
            for file in contribution.files
        ),
    )


def render_managed_instructions(
    contribution: AgentInstructions,
    *,
    target_path: PurePosixPath,
) -> RenderedAgentInstructions:
    contribution_component = quote(contribution.contribution_id, safe="")
    managed_block_component = quote(contribution.managed_block_id, safe="")
    marker_prefix = f"agent-memory-lab:{contribution_component}:{managed_block_component}"
    body = contribution.content.encode("utf-8")
    if not body.endswith(b"\n"):
        body += b"\n"
    content = (
        f"<!-- {marker_prefix}:start -->\n".encode()
        + body
        + f"<!-- {marker_prefix}:end -->\n".encode()
    )
    return RenderedAgentInstructions(
        contribution_id=contribution.contribution_id,
        owner=contribution.owner,
        target_path=target_path,
        managed_block_id=contribution.managed_block_id,
        content=content,
    )


def render_native_hook_bundle(
    contribution: AgentHookBundle,
    *,
    config_path: PurePosixPath,
    provider_id: str,
    native_hook_contract_version: str,
    event_names: Mapping[AgentHookEvent, str],
    matcher_names: Mapping[ToolCategory, str],
    provider_native_event_id_available: bool,
    cadence_effect_evidence_by_hook_id: Mapping[str, HookCadenceEffectEvidence] | None = None,
    required_feature_flags: tuple[str, ...] = (),
) -> RenderedAgentHookBundle:
    """Resolve a whole bundle before returning any provider-native configuration."""

    handler_paths = tuple(dict.fromkeys(hook.handler.relative_path for hook in contribution.hooks))
    if any(
        config_path == handler_path
        or config_path in handler_path.parents
        or handler_path in config_path.parents
        for handler_path in handler_paths
    ):
        raise AgentSetupRenderError("native hook configuration and handler paths must not overlap")

    evidence_by_hook_id = cadence_effect_evidence_by_hook_id or {}
    unknown_evidence = set(evidence_by_hook_id) - {hook.hook_id for hook in contribution.hooks}
    if unknown_evidence:
        raise AgentSetupRenderError("cadence/effect evidence names an undeclared hook")
    resolved_hooks: list[ResolvedAgentHook] = []
    for hook in contribution.hooks:
        try:
            native_event = event_names[hook.event]
        except KeyError as error:
            raise AgentSetupRenderError(
                f"hook {hook.hook_id} uses an unsupported event for this agent: "
                f"{hook.event.value}"
            ) from error
        native_matcher = None
        if hook.tool_category is not None:
            try:
                native_matcher = matcher_names[hook.tool_category]
            except KeyError as error:
                raise AgentSetupRenderError(
                    f"hook {hook.hook_id} uses an unsupported tool category for this agent: "
                    f"{hook.tool_category.value}"
                ) from error
        try:
            dispatch_policy = resolve_hook_dispatch_policy(
                provider_id=provider_id,
                native_hook_contract_version=native_hook_contract_version,
                effect_policy=hook.handler.effect_policy,
                provider_native_event_id_available=provider_native_event_id_available,
                cadence_effect_evidence=evidence_by_hook_id.get(hook.hook_id),
            )
        except HookDispatchAdmissionError as error:
            raise AgentSetupRenderError(f"hook {hook.hook_id}: {error}") from error
        relay_command = (
            str(HOOK_DISPATCH_RELAY_ENTRYPOINT),
            "--provider-id",
            provider_id,
            "--contribution-id",
            contribution.contribution_id,
            "--hook-id",
            hook.hook_id,
        )
        resolved_hooks.append(
            ResolvedAgentHook(
                hook_id=hook.hook_id,
                native_event=native_event,
                native_matcher=native_matcher,
                handler_path=hook.handler.relative_path,
                handler_content_sha256=hook.handler.content_sha256,
                handler_execution_policy=hook.handler.execution_policy,
                timeout_seconds=hook.handler.timeout_seconds,
                dispatch_policy=dispatch_policy,
                relay_command=relay_command,
            )
        )

    native_hooks: dict[str, list[dict[str, object]]] = {}
    for hook in resolved_hooks:
        registration: dict[str, object] = {
            "hooks": [
                {
                    "type": "command",
                    "command": shlex.join(hook.relay_command),
                    "timeout": hook.timeout_seconds,
                }
            ]
        }
        if hook.native_matcher is not None:
            registration["matcher"] = hook.native_matcher
        native_hooks.setdefault(hook.native_event, []).append(registration)
    configuration = (
        json.dumps(
            {"hooks": native_hooks},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        + b"\n"
    )
    handler_files: list[DeterministicFile] = []
    rendered_handler_paths: set[PurePosixPath] = set()
    for hook in contribution.hooks:
        if hook.handler.relative_path in rendered_handler_paths:
            continue
        rendered_handler_paths.add(hook.handler.relative_path)
        handler_files.append(
            DeterministicFile(
                relative_path=hook.handler.relative_path,
                content=hook.handler.content,
            )
        )
    return RenderedAgentHookBundle(
        contribution_id=contribution.contribution_id,
        owner=contribution.owner,
        provider_id=provider_id,
        native_hook_contract_version=native_hook_contract_version,
        config_path=config_path,
        configuration=configuration,
        resolved_hooks=tuple(resolved_hooks),
        handler_files=tuple(handler_files),
        relay_entrypoint=HOOK_DISPATCH_RELAY_ENTRYPOINT,
        required_feature_flags=required_feature_flags,
    )
