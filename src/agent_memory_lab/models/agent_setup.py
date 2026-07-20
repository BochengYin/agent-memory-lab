"""Provider-neutral agent setup contributions and deterministic render results."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath

from agent_memory_lab.models.hook_dispatch import HookDispatchPolicy, HookEffectPolicy
from agent_memory_lab.models.memory import (
    DeterministicFile,
    MemoryIntegrationPoint,
    validate_deterministic_file_set,
    validate_optional_sha256,
    validate_stable_identifier,
    validate_strict_relative_path,
)


@dataclass(frozen=True)
class SkillBundle:
    """Package-owned skill trees, relative to the selected Agent's skill root."""

    contribution_id: str
    owner: str
    files: tuple[DeterministicFile, ...]
    integration_point: MemoryIntegrationPoint = field(
        init=False,
        default=MemoryIntegrationPoint.AGENT_SKILLS,
    )

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("owner", self.owner)
        validate_deterministic_file_set("files", self.files, allow_empty=False)
        paths = tuple(file.relative_path for file in self.files)
        if len(paths) != len(set(paths)):
            raise ValueError("SkillBundle file paths must be unique")
        if any(len(path.parts) < 2 for path in paths):
            raise ValueError("SkillBundle files must be nested below a skill directory")
        skill_directories = {path.parts[0] for path in paths}
        if any(
            PurePosixPath(skill_directory, "SKILL.md") not in set(paths)
            for skill_directory in skill_directories
        ):
            raise ValueError("every skill directory must contain SKILL.md")


@dataclass(frozen=True)
class RenderedSkillBundle:
    """A package-owned skill tree resolved below one provider's project skill root."""

    contribution_id: str
    owner: str
    provider_id: str
    files: tuple[DeterministicFile, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("owner", self.owner)
        validate_stable_identifier("provider_id", self.provider_id)
        validate_deterministic_file_set("files", self.files, allow_empty=False)


@dataclass(frozen=True)
class ToolBundle:
    """One pinned local executable with an exact subcommand allowlist."""

    contribution_id: str
    owner: str
    executable: str
    version: str
    source_revision: str
    allowed_subcommands: tuple[tuple[str, ...], ...]
    integration_point: MemoryIntegrationPoint = field(
        init=False,
        default=MemoryIntegrationPoint.AGENT_TOOLS,
    )

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("owner", self.owner)
        validate_stable_identifier("executable", self.executable)
        validate_stable_identifier("version", self.version)
        if (
            not isinstance(self.source_revision, str)
            or len(self.source_revision) != 40
            or any(character not in "0123456789abcdef" for character in self.source_revision)
        ):
            raise ValueError("source_revision must be a lowercase 40-character Git object id")
        if (
            type(self.allowed_subcommands) is not tuple
            or not self.allowed_subcommands
            or any(
                type(command) is not tuple
                or not command
                or any(
                    not isinstance(token, str)
                    or not token
                    or token.startswith("-")
                    or any(character.isspace() for character in token)
                    or "\x00" in token
                    for token in command
                )
                for command in self.allowed_subcommands
            )
        ):
            raise ValueError("allowed_subcommands must contain safe non-empty argument tuples")
        if len(self.allowed_subcommands) != len(set(self.allowed_subcommands)):
            raise ValueError("allowed_subcommands must be unique")
        try:
            for command in self.allowed_subcommands:
                for token in command:
                    validate_stable_identifier("command token", token)
        except ValueError as error:
            raise ValueError(
                "allowed_subcommands must contain safe stable command tokens"
            ) from error


@dataclass(frozen=True)
class ResolvedToolArtifact:
    """Positive evidence for one exact executable already admitted in the Agent image."""

    evidence_id: str
    executable: str
    version: str
    source_revision: str
    container_path: PurePosixPath
    content_sha256: str

    def __post_init__(self) -> None:
        for name in ("evidence_id", "executable", "version"):
            validate_stable_identifier(name, getattr(self, name))
        if (
            not isinstance(self.source_revision, str)
            or len(self.source_revision) != 40
            or any(character not in "0123456789abcdef" for character in self.source_revision)
        ):
            raise ValueError("source_revision must be a lowercase 40-character Git object id")
        if (
            not isinstance(self.container_path, PurePosixPath)
            or not self.container_path.is_absolute()
            or self.container_path == PurePosixPath("/")
            or ".." in self.container_path.parts
            or "\x00" in str(self.container_path)
            or "," in str(self.container_path)
        ):
            raise ValueError("container_path must be a strict absolute POSIX executable path")
        if (
            not isinstance(self.content_sha256, str)
            or len(self.content_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.content_sha256)
        ):
            raise ValueError("content_sha256 must be a lowercase SHA-256 hex digest")


@dataclass(frozen=True)
class AgentInstructions:
    """One mechanism-owned standing-instruction block, never a whole project file."""

    contribution_id: str
    owner: str
    managed_block_id: str
    content: str
    integration_point: MemoryIntegrationPoint = field(
        init=False,
        default=MemoryIntegrationPoint.AGENT_INSTRUCTIONS,
    )

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("owner", self.owner)
        validate_stable_identifier("managed_block_id", self.managed_block_id)
        if not isinstance(self.content, str) or not self.content.strip():
            raise ValueError("content must be a non-empty instruction string")
        if "\x00" in self.content:
            raise ValueError("content must not contain a NUL character")
        if "<!-- agent-memory-lab:" in self.content:
            raise ValueError("content must not contain an Agent Memory Lab managed block marker")


@dataclass(frozen=True)
class RenderedAgentInstructions:
    """A provider target plus a managed block ready for transactional merging."""

    contribution_id: str
    owner: str
    target_path: PurePosixPath
    managed_block_id: str
    content: bytes

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("owner", self.owner)
        validate_stable_identifier("managed_block_id", self.managed_block_id)
        validate_strict_relative_path("target_path", self.target_path)
        if not isinstance(self.content, bytes) or not self.content:
            raise ValueError("content must be non-empty immutable bytes")


class AgentHookEvent(StrEnum):
    SESSION_START = "session_start"
    USER_PROMPT_SUBMIT = "user_prompt_submit"
    PRE_TOOL_USE = "pre_tool_use"
    POST_TOOL_USE = "post_tool_use"
    STOP = "stop"
    SESSION_END = "session_end"


class ToolCategory(StrEnum):
    SHELL_COMMAND = "shell_command"


class HookHandlerExecutionPolicy(StrEnum):
    LOCAL_ONLY = "local_only"


_TOOL_EVENTS = frozenset({AgentHookEvent.PRE_TOOL_USE, AgentHookEvent.POST_TOOL_USE})


def _paths_overlap(first: PurePosixPath, second: PurePosixPath) -> bool:
    return first == second or first in second.parents or second in first.parents


@dataclass(frozen=True)
class LocalHookHandler:
    """A hash-pinned executable asset resolved within the isolated CodingTask."""

    relative_path: PurePosixPath
    content: bytes
    timeout_seconds: int
    effect_policy: HookEffectPolicy
    execution_policy: HookHandlerExecutionPolicy = field(
        init=False,
        default=HookHandlerExecutionPolicy.LOCAL_ONLY,
    )

    def __post_init__(self) -> None:
        validate_strict_relative_path("relative_path", self.relative_path)
        if not isinstance(self.content, bytes) or not self.content:
            raise ValueError("content must be non-empty immutable bytes")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, int)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be a positive integer")
        if type(self.effect_policy) is not HookEffectPolicy:
            raise ValueError("effect_policy must be a HookEffectPolicy")

    @property
    def content_sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


@dataclass(frozen=True)
class AgentHook:
    """One local-only native hook declaration using provider-neutral vocabulary."""

    hook_id: str
    event: AgentHookEvent
    handler: LocalHookHandler
    tool_category: ToolCategory | None = None

    def __post_init__(self) -> None:
        validate_stable_identifier("hook_id", self.hook_id)
        if type(self.event) is not AgentHookEvent:
            raise ValueError("event must be an AgentHookEvent")
        if type(self.handler) is not LocalHookHandler:
            raise ValueError("handler must be a LocalHookHandler")
        if self.tool_category is not None and type(self.tool_category) is not ToolCategory:
            raise ValueError("tool_category must be a ToolCategory or None")
        if self.tool_category is not None and self.event not in _TOOL_EVENTS:
            raise ValueError("tool_category is valid only for tool-use hook events")


@dataclass(frozen=True)
class AgentHookBundle:
    """An immutable set of local-only hooks installed once per CodingTask."""

    contribution_id: str
    owner: str
    hooks: tuple[AgentHook, ...]
    integration_point: MemoryIntegrationPoint = field(
        init=False,
        default=MemoryIntegrationPoint.AGENT_NATIVE_HOOKS,
    )

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("owner", self.owner)
        if (
            type(self.hooks) is not tuple
            or not self.hooks
            or any(type(hook) is not AgentHook for hook in self.hooks)
        ):
            raise ValueError("hooks must be a non-empty tuple of AgentHook values")
        hook_ids = tuple(hook.hook_id for hook in self.hooks)
        if len(hook_ids) != len(set(hook_ids)):
            raise ValueError("AgentHookBundle hook ids must be unique")
        handler_content_by_path: dict[PurePosixPath, bytes] = {}
        for hook in self.hooks:
            existing_content = handler_content_by_path.setdefault(
                hook.handler.relative_path,
                hook.handler.content,
            )
            if existing_content != hook.handler.content:
                raise ValueError("one handler path cannot identify different local content")
        handler_paths = tuple(handler_content_by_path)
        if any(
            _paths_overlap(first, second)
            for index, first in enumerate(handler_paths)
            for second in handler_paths[index + 1 :]
        ):
            raise ValueError("distinct local hook handler paths must not overlap")


@dataclass(frozen=True)
class ResolvedAgentHook:
    """The exact provider event and matcher selected during rendering."""

    hook_id: str
    native_event: str
    native_matcher: str | None
    handler_path: PurePosixPath
    handler_content_sha256: str
    handler_execution_policy: HookHandlerExecutionPolicy
    timeout_seconds: int
    dispatch_policy: HookDispatchPolicy
    relay_command: tuple[str, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("hook_id", self.hook_id)
        if not isinstance(self.native_event, str) or not self.native_event:
            raise ValueError("native_event must be a non-empty string")
        if self.native_matcher is not None and (
            not isinstance(self.native_matcher, str) or not self.native_matcher
        ):
            raise ValueError("native_matcher must be a non-empty string or None")
        validate_strict_relative_path("handler_path", self.handler_path)
        if not isinstance(self.handler_content_sha256, str):
            raise ValueError("handler_content_sha256 must be a lowercase SHA-256 hex digest")
        validate_optional_sha256("handler_content_sha256", self.handler_content_sha256)
        if type(self.handler_execution_policy) is not HookHandlerExecutionPolicy:
            raise ValueError("handler_execution_policy must be a HookHandlerExecutionPolicy")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, int)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be a positive integer")
        if type(self.dispatch_policy) is not HookDispatchPolicy:
            raise ValueError("dispatch_policy must be a HookDispatchPolicy")
        if (
            type(self.relay_command) is not tuple
            or not self.relay_command
            or any(
                type(token) is not str or not token or "\x00" in token
                for token in self.relay_command
            )
        ):
            raise ValueError("relay_command must be a non-empty immutable argv tuple")


@dataclass(frozen=True)
class RenderedAgentHookBundle:
    """Provider-native hook configuration plus auditable resolution evidence."""

    contribution_id: str
    owner: str
    provider_id: str
    native_hook_contract_version: str
    config_path: PurePosixPath
    configuration: bytes
    resolved_hooks: tuple[ResolvedAgentHook, ...]
    handler_files: tuple[DeterministicFile, ...]
    relay_entrypoint: PurePosixPath
    required_feature_flags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("owner", self.owner)
        validate_stable_identifier("provider_id", self.provider_id)
        validate_stable_identifier(
            "native_hook_contract_version", self.native_hook_contract_version
        )
        validate_strict_relative_path("config_path", self.config_path)
        if not isinstance(self.configuration, bytes) or not self.configuration:
            raise ValueError("configuration must be non-empty immutable bytes")
        if type(self.resolved_hooks) is not tuple or any(
            type(hook) is not ResolvedAgentHook for hook in self.resolved_hooks
        ):
            raise ValueError("resolved_hooks must be a tuple of ResolvedAgentHook values")
        if len(self.resolved_hooks) == 0:
            raise ValueError("resolved_hooks must not be empty")
        if type(self.handler_files) is not tuple or any(
            type(handler) is not DeterministicFile for handler in self.handler_files
        ):
            raise ValueError("handler_files must be a tuple of DeterministicFile values")
        if (
            type(self.relay_entrypoint) is not PurePosixPath
            or not self.relay_entrypoint.is_absolute()
            or self.relay_entrypoint == PurePosixPath("/")
            or ".." in self.relay_entrypoint.parts
        ):
            raise ValueError("relay_entrypoint must be a strict absolute POSIX path")
        handler_paths = tuple(handler.relative_path for handler in self.handler_files)
        if not handler_paths or len(handler_paths) != len(set(handler_paths)):
            raise ValueError("handler_files paths must be non-empty and unique")
        if any(_paths_overlap(self.config_path, handler_path) for handler_path in handler_paths):
            raise ValueError("hook config and handler paths must not overlap")
        if any(
            _paths_overlap(first, second)
            for index, first in enumerate(handler_paths)
            for second in handler_paths[index + 1 :]
        ):
            raise ValueError("rendered hook handler paths must not overlap")
        if any(hook.handler_path not in set(handler_paths) for hook in self.resolved_hooks):
            raise ValueError("every resolved hook must reference one rendered handler file")
        if any(hook.relay_command[0] != str(self.relay_entrypoint) for hook in self.resolved_hooks):
            raise ValueError("every resolved hook must use the rendered relay entrypoint")
        handler_hashes = {
            handler.relative_path: hashlib.sha256(handler.content).hexdigest()
            for handler in self.handler_files
        }
        if any(
            hook.handler_content_sha256 != handler_hashes[hook.handler_path]
            for hook in self.resolved_hooks
        ):
            raise ValueError("resolved hook hash must match its rendered handler file")
        if type(self.required_feature_flags) is not tuple or any(
            not isinstance(flag, str) or not flag for flag in self.required_feature_flags
        ):
            raise ValueError("required_feature_flags must contain non-empty strings")
        if len(self.required_feature_flags) != len(set(self.required_feature_flags)):
            raise ValueError("required_feature_flags must be unique")
