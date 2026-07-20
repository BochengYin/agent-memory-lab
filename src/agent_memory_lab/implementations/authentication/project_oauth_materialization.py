"""Exact secret-free profiles for reusable project OAuth materialization."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath

from agent_memory_lab.authentication import AgentProvider, CredentialBootstrapMethod
from agent_memory_lab.authentication.official_oauth import (
    CLAUDE_CREDENTIAL_DOCUMENT_CONTRACT,
    CLAUDE_SUBSCRIPTION_SCOPES,
    CODEX_CREDENTIAL_DOCUMENT_CONTRACT,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256,
    ProjectOAuthKeychainLocation,
)
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID,
    PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256,
    REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID,
)

_PROFILE_SCHEMA_VERSION = "agent-memory-lab.project-oauth-materialization-profile/v1"
_CODEX_REQUESTED_SCOPES = ("openid", "profile")
_CLAUDE_PROFILE_CONTRACT_ID = "claude-code-project-oauth-source-v1"
_CODEX_PROFILE_CONTRACT_ID = "codex-project-oauth-source-v1"
_CLAUDE_CREDENTIAL_ROOT = PurePosixPath("/credential-store/.claude")
_CODEX_CREDENTIAL_ROOT = PurePosixPath("/credential-store/.codex")

CredentialDocumentContract = tuple[tuple[str, tuple[str, ...]], ...]


class ProjectOAuthPayloadKind(str, Enum):
    """The only project-owned payload admitted for each provider."""

    CLAUDE_REFRESH_TOKEN_AND_GRANTED_SCOPES = "claude_refresh_token_and_granted_scopes"
    CODEX_BYTE_EXACT_STRICT_AUTH_JSON = "codex_byte_exact_strict_auth_json"


@dataclass(frozen=True)
class ProjectOAuthMaterializationProfile:
    """Complete non-secret declaration for one reusable provider credential."""

    provider: AgentProvider
    profile_contract_id: str
    requested_scopes: tuple[str, ...]
    bootstrap_method: CredentialBootstrapMethod
    container_credential_root: PurePosixPath
    credential_file_path: PurePosixPath
    payload_kind: ProjectOAuthPayloadKind
    credential_document_contract: CredentialDocumentContract
    ambient_provider_credential_source_read: bool
    project_credential_source_read: bool
    host_credential_source_mounted: bool
    project_credential_source_persisted: bool
    raw_credential_values_persisted_in_run_artifacts: bool
    keychain_location: ProjectOAuthKeychainLocation
    keychain_state_contract_id: str
    keychain_state_contract_sha256: str
    keychain_helper_source_contract_id: str
    keychain_helper_source_contract_sha256: str
    document_pipe_contract_id: str
    document_pipe_contract_sha256: str
    profile_content_sha256: str = field(init=False)

    def __post_init__(self) -> None:
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")
        if self.bootstrap_method is not CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE:
            raise ValueError("project OAuth requires the approved project credential source")
        if (
            self.ambient_provider_credential_source_read is not False
            or self.project_credential_source_read is not True
            or self.host_credential_source_mounted is not False
            or self.project_credential_source_persisted is not True
            or self.raw_credential_values_persisted_in_run_artifacts is not False
        ):
            raise ValueError("project OAuth profile contains invalid credential-source facts")
        if (
            self.keychain_state_contract_id != PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID
            or self.keychain_state_contract_sha256 != PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256
            or self.keychain_helper_source_contract_id
            != PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID
            or self.keychain_helper_source_contract_sha256
            != PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256
            or self.document_pipe_contract_id != REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID
            or self.document_pipe_contract_sha256 != REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256
        ):
            raise ValueError("project OAuth profile differs from a bound implementation contract")

        if self.provider is AgentProvider.CLAUDE_CODE:
            if (
                self.profile_contract_id != _CLAUDE_PROFILE_CONTRACT_ID
                or self.requested_scopes != CLAUDE_SUBSCRIPTION_SCOPES
                or self.container_credential_root != _CLAUDE_CREDENTIAL_ROOT
                or self.credential_file_path != _CLAUDE_CREDENTIAL_ROOT / ".credentials.json"
                or self.payload_kind
                is not ProjectOAuthPayloadKind.CLAUDE_REFRESH_TOKEN_AND_GRANTED_SCOPES
                or self.credential_document_contract != CLAUDE_CREDENTIAL_DOCUMENT_CONTRACT
                or self.keychain_location != CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION
            ):
                raise ValueError("Claude project OAuth profile differs from the exact contract")
        elif (
            self.profile_contract_id != _CODEX_PROFILE_CONTRACT_ID
            or self.requested_scopes != _CODEX_REQUESTED_SCOPES
            or self.container_credential_root != _CODEX_CREDENTIAL_ROOT
            or self.credential_file_path != _CODEX_CREDENTIAL_ROOT / "auth.json"
            or self.payload_kind is not ProjectOAuthPayloadKind.CODEX_BYTE_EXACT_STRICT_AUTH_JSON
            or self.credential_document_contract != CODEX_CREDENTIAL_DOCUMENT_CONTRACT
            or self.keychain_location != CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION
        ):
            raise ValueError("Codex project OAuth profile differs from the exact contract")

        object.__setattr__(
            self,
            "profile_content_sha256",
            _profile_content_sha256(self),
        )


def build_project_oauth_materialization_profile(
    provider: AgentProvider,
) -> ProjectOAuthMaterializationProfile:
    """Build the one admitted reusable materialization profile for ``provider``."""

    if type(provider) is not AgentProvider:
        raise ValueError("provider must be an AgentProvider")
    if provider is AgentProvider.CLAUDE_CODE:
        profile_contract_id = _CLAUDE_PROFILE_CONTRACT_ID
        requested_scopes = CLAUDE_SUBSCRIPTION_SCOPES
        credential_root = _CLAUDE_CREDENTIAL_ROOT
        credential_file_path = credential_root / ".credentials.json"
        payload_kind = ProjectOAuthPayloadKind.CLAUDE_REFRESH_TOKEN_AND_GRANTED_SCOPES
        credential_document_contract = CLAUDE_CREDENTIAL_DOCUMENT_CONTRACT
        keychain_location = CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION
    else:
        profile_contract_id = _CODEX_PROFILE_CONTRACT_ID
        requested_scopes = _CODEX_REQUESTED_SCOPES
        credential_root = _CODEX_CREDENTIAL_ROOT
        credential_file_path = credential_root / "auth.json"
        payload_kind = ProjectOAuthPayloadKind.CODEX_BYTE_EXACT_STRICT_AUTH_JSON
        credential_document_contract = CODEX_CREDENTIAL_DOCUMENT_CONTRACT
        keychain_location = CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION

    return ProjectOAuthMaterializationProfile(
        provider=provider,
        profile_contract_id=profile_contract_id,
        requested_scopes=requested_scopes,
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
        container_credential_root=credential_root,
        credential_file_path=credential_file_path,
        payload_kind=payload_kind,
        credential_document_contract=credential_document_contract,
        ambient_provider_credential_source_read=False,
        project_credential_source_read=True,
        host_credential_source_mounted=False,
        project_credential_source_persisted=True,
        raw_credential_values_persisted_in_run_artifacts=False,
        keychain_location=keychain_location,
        keychain_state_contract_id=PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
        keychain_state_contract_sha256=PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256,
        keychain_helper_source_contract_id=(PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID),
        keychain_helper_source_contract_sha256=(
            PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256
        ),
        document_pipe_contract_id=REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID,
        document_pipe_contract_sha256=REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256,
    )


def _profile_content_sha256(profile: ProjectOAuthMaterializationProfile) -> str:
    payload = {
        "bootstrap_method": profile.bootstrap_method.value,
        "container": {
            "credential_file_path": str(profile.credential_file_path),
            "credential_root": str(profile.container_credential_root),
        },
        "credential_document_contract": profile.credential_document_contract,
        "credential_source_facts": {
            "ambient_provider_credential_source_read": (
                profile.ambient_provider_credential_source_read
            ),
            "host_credential_source_mounted": profile.host_credential_source_mounted,
            "project_credential_source_persisted": (profile.project_credential_source_persisted),
            "project_credential_source_read": profile.project_credential_source_read,
            "raw_credential_values_persisted_in_run_artifacts": (
                profile.raw_credential_values_persisted_in_run_artifacts
            ),
        },
        "implementation_contracts": {
            "document_pipe": (
                profile.document_pipe_contract_id,
                profile.document_pipe_contract_sha256,
            ),
            "keychain_helper_source": (
                profile.keychain_helper_source_contract_id,
                profile.keychain_helper_source_contract_sha256,
            ),
            "keychain_state": (
                profile.keychain_state_contract_id,
                profile.keychain_state_contract_sha256,
            ),
        },
        "keychain_location": {
            "account": profile.keychain_location.account,
            "service": profile.keychain_location.service,
        },
        "payload_kind": profile.payload_kind.value,
        "profile_contract_id": profile.profile_contract_id,
        "provider": profile.provider.value,
        "requested_scopes": profile.requested_scopes,
        "schema_version": _PROFILE_SCHEMA_VERSION,
    }
    return hashlib.sha256(
        json.dumps(
            payload,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
