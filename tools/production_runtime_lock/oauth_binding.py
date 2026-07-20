"""Authoritative construction of provider OAuth feasibility runtime bindings."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAuthFeasibilityRuntimeBinding,
)
from agent_memory_lab.cli.production_runtime_lock import (
    build_oauth_gateway_feasibility_contract,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
)
from agent_memory_lab.models.experiment import RuntimeContractPin
from tools.production_runtime_image.build import (
    compute_harness_source_sha256,
)
from tools.production_runtime_image.constants import TARGET_PLATFORM
from tools.production_runtime_image.lock import load_production_image_lock

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PRODUCTION_IMAGE_ROOT = REPOSITORY_ROOT / "tools" / "production_runtime_image"
PRODUCTION_IMAGE_LOCK_PATH = PRODUCTION_IMAGE_ROOT / "production-image.lock.json"
AGENT_IMAGE_ADMISSION_MANIFEST_PATH = PRODUCTION_IMAGE_ROOT / "agent-image-admission.json"

_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_CLI_ID = {
    AgentProvider.CLAUDE_CODE: "claude",
    AgentProvider.CODEX: "codex",
}
_CODING_AGENT_ID = {
    AgentProvider.CLAUDE_CODE: "claude-code",
    AgentProvider.CODEX: "codex",
}


def build_oauth_feasibility_runtime_binding(
    *,
    provider: AgentProvider,
    harness_source_sha256: str,
    agent_image_content_id: str,
    platform: str,
    cli_versions: tuple[ContainerCliVersion, ...],
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration,
) -> OAuthFeasibilityRuntimeBinding:
    """Bind one live OAuth result to current production contract components."""

    if type(provider) is not AgentProvider:
        raise TypeError("provider must be an AgentProvider")
    if type(harness_source_sha256) is not str or _SHA256.fullmatch(harness_source_sha256) is None:
        raise ValueError("harness_source_sha256 must be a lowercase SHA-256")
    if (
        type(agent_image_content_id) is not str
        or _CONTENT_ID.fullmatch(agent_image_content_id) is None
    ):
        raise ValueError("agent_image_content_id must be a SHA-256 content id")
    if platform != TARGET_PLATFORM:
        raise ValueError("OAuth feasibility platform is not the frozen target")
    if type(cli_versions) is not tuple or any(
        type(value) is not ContainerCliVersion for value in cli_versions
    ):
        raise TypeError("cli_versions must contain ContainerCliVersion values")
    expected_cli_id = _CLI_ID[provider]
    matches = tuple(value for value in cli_versions if value.cli_id == expected_cli_id)
    if len(matches) != 1:
        raise ValueError("OAuth feasibility binding requires one exact provider CLI")
    cli = matches[0]
    if type(project_oauth_source) is not ProjectOAuthSourceRuntimeConfiguration:
        raise TypeError("project_oauth_source must be a ProjectOAuthSourceRuntimeConfiguration")
    credential = build_project_oauth_materialization_profile(provider)
    return OAuthFeasibilityRuntimeBinding(
        provider=provider,
        coding_agent_id=_CODING_AGENT_ID[provider],
        harness_source_sha256=harness_source_sha256,
        agent_image_content_id=agent_image_content_id,
        platform=platform,
        cli_id=cli.cli_id,
        cli_version=cli.version,
        cli_executable_path=cli.executable_path,
        gateway_feasibility_contract=(
            build_oauth_gateway_feasibility_contract(
                provider,
                project_oauth_source_profile=project_oauth_source.profile,
            )
        ),
        credential_materialization_profile=RuntimeContractPin(
            credential.profile_contract_id,
            credential.profile_content_sha256,
        ),
        project_oauth_source=project_oauth_source,
    )


def build_current_oauth_feasibility_runtime_binding(
    provider: AgentProvider,
    *,
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration,
) -> OAuthFeasibilityRuntimeBinding:
    """Resolve the repo-owned image lock and manifest without provider access."""

    if type(provider) is not AgentProvider:
        raise TypeError("provider must be an AgentProvider")
    try:
        lock = load_production_image_lock(PRODUCTION_IMAGE_LOCK_PATH)
    except RuntimeError:
        raise ValueError(
            "production image lock does not match the current harness source"
        ) from None
    manifest = _load_json_object(AGENT_IMAGE_ADMISSION_MANIFEST_PATH)
    if (
        lock.target_platform != TARGET_PLATFORM
        or lock.harness_source_sha256 != compute_harness_source_sha256()
    ):
        raise ValueError("production image lock does not match the current harness source")
    agent_image_content_id = lock.image_content_id
    if (
        type(agent_image_content_id) is not str
        or _CONTENT_ID.fullmatch(agent_image_content_id) is None
    ):
        raise ValueError("production Agent image content id is not digest-pinned")
    cli_versions = _parse_cli_versions(manifest)
    return build_oauth_feasibility_runtime_binding(
        provider=provider,
        harness_source_sha256=lock.harness_source_sha256,
        agent_image_content_id=agent_image_content_id,
        platform=lock.target_platform,
        cli_versions=cli_versions,
        project_oauth_source=project_oauth_source,
    )


def _parse_cli_versions(
    manifest: dict[str, object],
) -> tuple[ContainerCliVersion, ...]:
    values = manifest.get("cli_versions")
    if manifest.get("schema_version") != 1 or type(values) is not list:
        raise ValueError("Agent image admission manifest is invalid")
    parsed: list[ContainerCliVersion] = []
    for value in values:
        if type(value) is not dict or set(value) != {"cli_id", "executable_path", "version"}:
            raise ValueError("Agent image CLI declaration is invalid")
        path_text = value["executable_path"]
        if type(path_text) is not str:
            raise ValueError("Agent image CLI path is invalid")
        path = PurePosixPath(path_text)
        if str(path) != path_text:
            raise ValueError("Agent image CLI path is not canonical")
        parsed.append(
            ContainerCliVersion(
                cli_id=value["cli_id"],
                executable_path=path,
                version=value["version"],
            )
        )
    return tuple(parsed)


def _load_json_object(path: Path) -> dict[str, object]:
    try:
        value = json.loads(
            path.read_bytes(),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        raise ValueError(f"{path.name} is invalid") from None
    if type(value) is not dict:
        raise ValueError(f"{path.name} is invalid")
    return value


def _unique_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if type(key) is not str or key in value:
            raise ValueError
        value[key] = item
    return value


def _reject_json_constant(_value: str) -> object:
    raise ValueError
