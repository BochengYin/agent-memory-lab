"""Canonical secret-free runtime binding for the reusable project OAuth source."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from agent_memory_lab.authentication import AgentProvider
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
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256,
    REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID,
)
from agent_memory_lab.models.experiment import RuntimeContractPin

PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID = "agent-memory-lab-project-oauth-source-runtime-v1"
_SCHEMA_VERSION = "agent-memory-lab.project-oauth-source-runtime/v1"
_HELPER_BASENAME = "agent-memory-lab-oauth-keychain"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_TOP_LEVEL_FIELDS = {
    "schema_version",
    "profile_contract_id",
    "platform",
    "helper",
    "lock_root",
    "implementation_contracts",
    "materialization_profiles",
    "keychain_locations",
    "formal_run",
    "profile_content_sha256",
}


@dataclass(frozen=True)
class ProjectOAuthImplementationContractPin:
    """One exact pre-existing implementation contract identity and digest."""

    contract_id: str
    content_sha256: str

    def __post_init__(self) -> None:
        if type(self.contract_id) is not str or not self.contract_id:
            raise ValueError("implementation contract_id must be non-empty")
        _validate_sha256(
            self.content_sha256,
            "implementation contract content_sha256",
        )


@dataclass(frozen=True)
class ProjectOAuthSourceRuntimeConfiguration:
    """One complete non-secret preimage for the host project credential source."""

    helper_executable: Path
    helper_content_sha256: str
    lock_root: Path
    platform: str
    keychain_state_contract: ProjectOAuthImplementationContractPin
    keychain_helper_source_contract: ProjectOAuthImplementationContractPin
    document_pipe_contract: ProjectOAuthImplementationContractPin
    materialization_profiles: tuple[RuntimeContractPin, ...]
    keychain_locations: tuple[ProjectOAuthKeychainLocation, ...]
    formal_run_implicit_enrollment: bool
    formal_run_user_interaction: bool
    ready_preflight_before_artifact: bool
    profile: RuntimeContractPin = field(init=False)

    def __post_init__(self) -> None:
        _validate_absolute_path(
            self.helper_executable,
            "helper_executable",
            basename=_HELPER_BASENAME,
        )
        _validate_sha256(
            self.helper_content_sha256,
            "helper_content_sha256",
        )
        _validate_absolute_path(self.lock_root, "lock_root")
        if self.platform != "darwin":
            raise ValueError("project OAuth source platform must be darwin")
        expected_contracts = (
            ProjectOAuthImplementationContractPin(
                PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
                PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256,
            ),
            ProjectOAuthImplementationContractPin(
                PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID,
                PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256,
            ),
            ProjectOAuthImplementationContractPin(
                REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID,
                REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256,
            ),
        )
        actual_contracts = (
            self.keychain_state_contract,
            self.keychain_helper_source_contract,
            self.document_pipe_contract,
        )
        if actual_contracts != expected_contracts:
            raise ValueError("project OAuth source implementation contracts are not canonical")
        expected_profiles = _materialization_profile_pins()
        if self.materialization_profiles != expected_profiles:
            raise ValueError("project OAuth source materialization profiles are not canonical")
        if self.keychain_locations != _keychain_locations():
            raise ValueError("project OAuth source Keychain locations are not canonical")
        if (
            self.formal_run_implicit_enrollment is not False
            or self.formal_run_user_interaction is not False
            or self.ready_preflight_before_artifact is not True
        ):
            raise ValueError(
                "formal project OAuth source must preflight READY without enrollment or UI"
            )
        object.__setattr__(
            self,
            "profile",
            RuntimeContractPin(
                PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
                _profile_content_sha256(self),
            ),
        )


def build_project_oauth_source_runtime_configuration(
    *,
    helper_executable: Path,
    helper_content_sha256: str,
    lock_root: Path,
) -> ProjectOAuthSourceRuntimeConfiguration:
    """Build the sole admitted host-source runtime profile from caller-supplied pins."""

    return ProjectOAuthSourceRuntimeConfiguration(
        helper_executable=helper_executable,
        helper_content_sha256=helper_content_sha256,
        lock_root=lock_root,
        platform="darwin",
        keychain_state_contract=ProjectOAuthImplementationContractPin(
            PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
            PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256,
        ),
        keychain_helper_source_contract=ProjectOAuthImplementationContractPin(
            PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID,
            PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256,
        ),
        document_pipe_contract=ProjectOAuthImplementationContractPin(
            REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID,
            REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256,
        ),
        materialization_profiles=_materialization_profile_pins(),
        keychain_locations=_keychain_locations(),
        formal_run_implicit_enrollment=False,
        formal_run_user_interaction=False,
        ready_preflight_before_artifact=True,
    )


def project_oauth_source_runtime_configuration_payload(
    configuration: ProjectOAuthSourceRuntimeConfiguration,
) -> dict[str, object]:
    """Return the canonical JSON-compatible preimage plus its commitment."""

    if type(configuration) is not ProjectOAuthSourceRuntimeConfiguration:
        raise TypeError("configuration must be a ProjectOAuthSourceRuntimeConfiguration")
    payload = _profile_payload(configuration)
    payload["profile_content_sha256"] = configuration.profile.content_sha256
    return payload


def parse_project_oauth_source_runtime_configuration(
    value: object,
) -> ProjectOAuthSourceRuntimeConfiguration:
    """Parse only the current exact wire shape; aliases and drift fail closed."""

    raw = _exact_mapping(value, _TOP_LEVEL_FIELDS)
    if (
        raw["schema_version"] != _SCHEMA_VERSION
        or raw["profile_contract_id"] != PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID
        or raw["platform"] != "darwin"
    ):
        raise ValueError("project OAuth source runtime identity is unsupported")
    helper = _exact_mapping(
        raw["helper"],
        {"absolute_path", "content_sha256"},
    )
    contracts = _exact_mapping(
        raw["implementation_contracts"],
        {"keychain_state", "keychain_helper_source", "document_pipe"},
    )
    _require_exact_pin(
        contracts["keychain_state"],
        PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
        PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256,
    )
    _require_exact_pin(
        contracts["keychain_helper_source"],
        PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_ID,
        PROJECT_OAUTH_KEYCHAIN_HELPER_SOURCE_CONTRACT_SHA256,
    )
    _require_exact_pin(
        contracts["document_pipe"],
        REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID,
        REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256,
    )
    formal_run = _exact_mapping(
        raw["formal_run"],
        {
            "implicit_enrollment",
            "ready_preflight_before_artifact",
            "user_interaction",
        },
    )
    if formal_run != {
        "implicit_enrollment": False,
        "ready_preflight_before_artifact": True,
        "user_interaction": False,
    }:
        raise ValueError("formal project OAuth source policy is unsupported")
    _require_materialization_profiles(raw["materialization_profiles"])
    _require_keychain_locations(raw["keychain_locations"])
    helper_path = _path(helper["absolute_path"], "helper.absolute_path")
    helper_sha256 = _sha256(
        helper["content_sha256"],
        "helper.content_sha256",
    )
    lock_root = _path(raw["lock_root"], "lock_root")
    configuration = build_project_oauth_source_runtime_configuration(
        helper_executable=helper_path,
        helper_content_sha256=helper_sha256,
        lock_root=lock_root,
    )
    if raw["profile_content_sha256"] != configuration.profile.content_sha256:
        raise ValueError("project OAuth source profile commitment differs")
    return configuration


def _profile_content_sha256(
    configuration: ProjectOAuthSourceRuntimeConfiguration,
) -> str:
    return hashlib.sha256(
        json.dumps(
            _profile_payload(configuration),
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _profile_payload(
    configuration: ProjectOAuthSourceRuntimeConfiguration,
) -> dict[str, object]:
    return {
        "schema_version": _SCHEMA_VERSION,
        "profile_contract_id": PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
        "platform": configuration.platform,
        "helper": {
            "absolute_path": str(configuration.helper_executable),
            "content_sha256": configuration.helper_content_sha256,
        },
        "lock_root": str(configuration.lock_root),
        "implementation_contracts": {
            "keychain_state": _pin_payload(configuration.keychain_state_contract),
            "keychain_helper_source": _pin_payload(configuration.keychain_helper_source_contract),
            "document_pipe": _pin_payload(configuration.document_pipe_contract),
        },
        "materialization_profiles": [
            _pin_payload(profile) for profile in configuration.materialization_profiles
        ],
        "keychain_locations": [
            {
                "provider": location.provider.value,
                "service": location.service,
                "account": location.account,
            }
            for location in configuration.keychain_locations
        ],
        "formal_run": {
            "implicit_enrollment": configuration.formal_run_implicit_enrollment,
            "ready_preflight_before_artifact": (configuration.ready_preflight_before_artifact),
            "user_interaction": configuration.formal_run_user_interaction,
        },
    }


def _pin_payload(
    pin: RuntimeContractPin | ProjectOAuthImplementationContractPin,
) -> dict[str, str]:
    return {
        "contract_id": pin.contract_id,
        "content_sha256": pin.content_sha256,
    }


def _materialization_profile_pins() -> tuple[RuntimeContractPin, ...]:
    return tuple(
        RuntimeContractPin(
            profile.profile_contract_id,
            profile.profile_content_sha256,
        )
        for profile in (
            build_project_oauth_materialization_profile(AgentProvider.CLAUDE_CODE),
            build_project_oauth_materialization_profile(AgentProvider.CODEX),
        )
    )


def _keychain_locations() -> tuple[ProjectOAuthKeychainLocation, ...]:
    return (
        CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
        CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    )


def _require_materialization_profiles(value: object) -> None:
    if type(value) is not list:
        raise ValueError("project OAuth source materialization_profiles must be a list")
    expected = [_pin_payload(profile) for profile in _materialization_profile_pins()]
    if value != expected:
        raise ValueError("project OAuth source materialization profiles differ")


def _require_keychain_locations(value: object) -> None:
    expected = [
        {
            "provider": location.provider.value,
            "service": location.service,
            "account": location.account,
        }
        for location in _keychain_locations()
    ]
    if value != expected:
        raise ValueError("project OAuth source Keychain locations differ")


def _require_exact_pin(
    value: object,
    contract_id: str,
    content_sha256: str,
) -> None:
    raw = _exact_mapping(value, {"contract_id", "content_sha256"})
    if raw != {
        "contract_id": contract_id,
        "content_sha256": content_sha256,
    }:
        raise ValueError("project OAuth source implementation contract differs")


def _exact_mapping(
    value: object,
    expected_fields: set[str],
) -> dict[str, object]:
    if type(value) is not dict or set(value) != expected_fields:
        raise ValueError("project OAuth source runtime fields differ")
    return value


def _validate_absolute_path(
    value: Path,
    name: str,
    *,
    basename: str | None = None,
) -> None:
    if (
        not isinstance(value, Path)
        or not value.is_absolute()
        or ".." in value.parts
        or "\x00" in str(value)
        or (basename is not None and value.name != basename)
    ):
        raise ValueError(f"{name} must be one strict absolute path")


def _validate_sha256(value: str, name: str) -> None:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{name} must be one lowercase SHA-256")


def _path(value: object, name: str) -> Path:
    if type(value) is not str:
        raise ValueError(f"{name} must be one strict absolute path")
    parsed = Path(value)
    if str(parsed) != value:
        raise ValueError(f"{name} must be one canonical absolute path")
    _validate_absolute_path(
        parsed,
        name,
        basename=_HELPER_BASENAME if name == "helper.absolute_path" else None,
    )
    return parsed


def _sha256(value: object, name: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{name} must be one lowercase SHA-256")
    _validate_sha256(value, name)
    return value
