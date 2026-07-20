"""Provider-neutral retained evidence for reusable project OAuth ownership."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, fields

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
)
from agent_memory_lab.models.memory import validate_stable_identifier

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class ProjectOAuthAttemptWritebackEvidence:
    """One stopped Attempt's durable project-Keychain rotation receipt."""

    attempt_id: str
    registration_context_sha256: str
    registered_value_count: int
    generation: int
    state: str = "IN_USE"
    rotation_writeback_completed: bool = True
    after_agent_process_stop: bool = True
    before_agent_phase_seal: bool = True

    def __post_init__(self) -> None:
        validate_stable_identifier("attempt_id", self.attempt_id)
        if (
            _SHA256.fullmatch(self.registration_context_sha256) is None
            or type(self.registered_value_count) is not int
            or self.registered_value_count <= 0
            or type(self.generation) is not int
            or self.generation <= 0
            or self.state != "IN_USE"
            or self.rotation_writeback_completed is not True
            or self.after_agent_process_stop is not True
            or self.before_agent_phase_seal is not True
        ):
            raise ValueError("project OAuth Attempt writeback is invalid")


@dataclass(frozen=True)
class ProjectOAuthLifecycleEvidence:
    """Provider-neutral READY-to-READY CodingTask ownership evidence."""

    provider: AgentProvider
    source_runtime_profile_contract_id: str
    source_runtime_profile_content_sha256: str
    materialization_profile_contract_id: str
    materialization_profile_content_sha256: str
    coding_task_id: str
    gateway_identity_id: str
    registration_context_sha256: str
    readiness_state: str
    readiness_generation: int
    initial_writeback_state: str
    initial_writeback_generation: int
    initial_writeback_registered_value_count: int
    initial_writeback_completed: bool
    attempt_writebacks: tuple[
        ProjectOAuthAttemptWritebackEvidence,
        ProjectOAuthAttemptWritebackEvidence,
    ]
    release_state: str
    release_generation: int
    release_rotation_writeback_completed: bool
    materialization_destruction_proven: bool
    ambient_provider_credential_source_read: bool
    project_credential_source_read: bool
    host_credential_source_mounted: bool
    project_credential_source_persisted: bool
    raw_credential_values_persisted_in_run_artifacts: bool
    canonical_evidence_sha256: str

    def __post_init__(self) -> None:
        if type(self.provider) is not AgentProvider:
            raise ValueError("project OAuth lifecycle provider is invalid")
        profile = build_project_oauth_materialization_profile(self.provider)
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        validate_stable_identifier(
            "gateway_identity_id",
            self.gateway_identity_id,
        )
        if (
            self.source_runtime_profile_contract_id != PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID
            or _SHA256.fullmatch(self.source_runtime_profile_content_sha256) is None
            or self.materialization_profile_contract_id != profile.profile_contract_id
            or self.materialization_profile_content_sha256 != profile.profile_content_sha256
            or _SHA256.fullmatch(self.registration_context_sha256) is None
            or self.readiness_state != "READY"
            or type(self.readiness_generation) is not int
            or self.readiness_generation <= 0
            or self.initial_writeback_state != "IN_USE"
            or self.initial_writeback_generation != self.readiness_generation + 1
            or type(self.initial_writeback_registered_value_count) is not int
            or self.initial_writeback_registered_value_count <= 0
            or self.initial_writeback_completed is not True
            or type(self.attempt_writebacks) is not tuple
            or len(self.attempt_writebacks) != 2
            or any(
                type(item) is not ProjectOAuthAttemptWritebackEvidence
                or item.registration_context_sha256 != self.registration_context_sha256
                or item.generation != self.initial_writeback_generation + index + 1
                for index, item in enumerate(self.attempt_writebacks)
            )
            or len({item.attempt_id for item in self.attempt_writebacks}) != 2
            or self.release_state != "READY"
            or self.release_generation != self.attempt_writebacks[-1].generation
            or self.release_rotation_writeback_completed is not True
            or self.materialization_destruction_proven is not True
            or self.ambient_provider_credential_source_read is not False
            or self.project_credential_source_read is not True
            or self.host_credential_source_mounted is not False
            or self.project_credential_source_persisted is not True
            or self.raw_credential_values_persisted_in_run_artifacts is not False
            or _SHA256.fullmatch(self.canonical_evidence_sha256) is None
        ):
            raise ValueError("project OAuth lifecycle evidence is invalid")
        expected = hashlib.sha256(
            _canonical_json(
                project_oauth_lifecycle_evidence_payload(
                    self,
                    include_canonical_hash=False,
                )
            )
        ).hexdigest()
        if self.canonical_evidence_sha256 != expected:
            raise ValueError("project OAuth lifecycle commitment is invalid")


def build_project_oauth_lifecycle_evidence(
    *,
    provider: AgentProvider,
    source_runtime_profile_contract_id: str,
    source_runtime_profile_content_sha256: str,
    materialization_profile_contract_id: str,
    materialization_profile_content_sha256: str,
    coding_task_id: str,
    gateway_identity_id: str,
    registration_context_sha256: str,
    readiness_generation: int,
    initial_writeback_generation: int,
    initial_writeback_registered_value_count: int,
    attempt_writebacks: tuple[
        ProjectOAuthAttemptWritebackEvidence,
        ProjectOAuthAttemptWritebackEvidence,
    ],
    release_generation: int,
) -> ProjectOAuthLifecycleEvidence:
    """Build the fixed success lifecycle and bind its canonical preimage."""

    values: dict[str, object] = {
        "provider": provider,
        "source_runtime_profile_contract_id": (source_runtime_profile_contract_id),
        "source_runtime_profile_content_sha256": (source_runtime_profile_content_sha256),
        "materialization_profile_contract_id": (materialization_profile_contract_id),
        "materialization_profile_content_sha256": (materialization_profile_content_sha256),
        "coding_task_id": coding_task_id,
        "gateway_identity_id": gateway_identity_id,
        "registration_context_sha256": registration_context_sha256,
        "readiness_state": "READY",
        "readiness_generation": readiness_generation,
        "initial_writeback_state": "IN_USE",
        "initial_writeback_generation": initial_writeback_generation,
        "initial_writeback_registered_value_count": (initial_writeback_registered_value_count),
        "initial_writeback_completed": True,
        "attempt_writebacks": attempt_writebacks,
        "release_state": "READY",
        "release_generation": release_generation,
        "release_rotation_writeback_completed": True,
        "materialization_destruction_proven": True,
        "ambient_provider_credential_source_read": False,
        "project_credential_source_read": True,
        "host_credential_source_mounted": False,
        "project_credential_source_persisted": True,
        "raw_credential_values_persisted_in_run_artifacts": False,
    }
    provisional = object.__new__(ProjectOAuthLifecycleEvidence)
    for name, value in values.items():
        object.__setattr__(provisional, name, value)
    object.__setattr__(provisional, "canonical_evidence_sha256", "0" * 64)
    commitment = hashlib.sha256(
        _canonical_json(
            project_oauth_lifecycle_evidence_payload(
                provisional,
                include_canonical_hash=False,
            )
        )
    ).hexdigest()
    return ProjectOAuthLifecycleEvidence(
        **values,
        canonical_evidence_sha256=commitment,
    )


def project_oauth_lifecycle_evidence_payload(
    evidence: ProjectOAuthLifecycleEvidence,
    *,
    include_canonical_hash: bool = True,
) -> dict[str, object]:
    """Return the canonical provider-neutral lifecycle preimage."""

    payload: dict[str, object] = {
        "provider": evidence.provider.value,
        "source_runtime_profile": {
            "contract_id": evidence.source_runtime_profile_contract_id,
            "content_sha256": (evidence.source_runtime_profile_content_sha256),
        },
        "materialization_profile": {
            "contract_id": evidence.materialization_profile_contract_id,
            "content_sha256": (evidence.materialization_profile_content_sha256),
        },
        "coding_task_id": evidence.coding_task_id,
        "gateway_identity_id": evidence.gateway_identity_id,
        "registration_context_sha256": (evidence.registration_context_sha256),
        "readiness": {
            "state": evidence.readiness_state,
            "generation": evidence.readiness_generation,
        },
        "initial_writeback": {
            "state": evidence.initial_writeback_state,
            "generation": evidence.initial_writeback_generation,
            "registered_value_count": (evidence.initial_writeback_registered_value_count),
            "rotation_writeback_completed": (evidence.initial_writeback_completed),
        },
        "attempt_writebacks": [_record_payload(item) for item in evidence.attempt_writebacks],
        "release": {
            "state": evidence.release_state,
            "generation": evidence.release_generation,
            "rotation_writeback_completed": (evidence.release_rotation_writeback_completed),
            "materialization_destruction_proven": (evidence.materialization_destruction_proven),
        },
        "credential_source": {
            "ambient_provider_credential_source_read": (
                evidence.ambient_provider_credential_source_read
            ),
            "project_credential_source_read": (evidence.project_credential_source_read),
            "host_credential_source_mounted": (evidence.host_credential_source_mounted),
            "project_credential_source_persisted": (evidence.project_credential_source_persisted),
            "raw_credential_values_persisted_in_run_artifacts": (
                evidence.raw_credential_values_persisted_in_run_artifacts
            ),
        },
    }
    if include_canonical_hash:
        payload["canonical_evidence_sha256"] = evidence.canonical_evidence_sha256
    return payload


def parse_project_oauth_lifecycle_evidence(
    value: object,
) -> ProjectOAuthLifecycleEvidence:
    """Strictly rebuild one canonical provider-neutral lifecycle."""

    try:
        raw = _exact_object(
            value,
            {
                "provider",
                "source_runtime_profile",
                "materialization_profile",
                "coding_task_id",
                "gateway_identity_id",
                "registration_context_sha256",
                "readiness",
                "initial_writeback",
                "attempt_writebacks",
                "release",
                "credential_source",
                "canonical_evidence_sha256",
            },
        )
        source = _exact_object(
            raw["source_runtime_profile"],
            {"contract_id", "content_sha256"},
        )
        profile = _exact_object(
            raw["materialization_profile"],
            {"contract_id", "content_sha256"},
        )
        readiness = _exact_object(raw["readiness"], {"state", "generation"})
        initial = _exact_object(
            raw["initial_writeback"],
            {
                "state",
                "generation",
                "registered_value_count",
                "rotation_writeback_completed",
            },
        )
        release = _exact_object(
            raw["release"],
            {
                "state",
                "generation",
                "rotation_writeback_completed",
                "materialization_destruction_proven",
            },
        )
        credential_source = _exact_object(
            raw["credential_source"],
            {
                "ambient_provider_credential_source_read",
                "project_credential_source_read",
                "host_credential_source_mounted",
                "project_credential_source_persisted",
                "raw_credential_values_persisted_in_run_artifacts",
            },
        )
        writebacks = _exact_list(raw["attempt_writebacks"], 2)
        return ProjectOAuthLifecycleEvidence(
            provider=AgentProvider(_string(raw["provider"])),
            source_runtime_profile_contract_id=_string(source["contract_id"]),
            source_runtime_profile_content_sha256=_sha256(source["content_sha256"]),
            materialization_profile_contract_id=_string(profile["contract_id"]),
            materialization_profile_content_sha256=_sha256(profile["content_sha256"]),
            coding_task_id=_string(raw["coding_task_id"]),
            gateway_identity_id=_string(raw["gateway_identity_id"]),
            registration_context_sha256=_sha256(raw["registration_context_sha256"]),
            readiness_state=_string(readiness["state"]),
            readiness_generation=_integer(readiness["generation"]),
            initial_writeback_state=_string(initial["state"]),
            initial_writeback_generation=_integer(initial["generation"]),
            initial_writeback_registered_value_count=_integer(initial["registered_value_count"]),
            initial_writeback_completed=_boolean(initial["rotation_writeback_completed"]),
            attempt_writebacks=(
                _parse_attempt_writeback(writebacks[0]),
                _parse_attempt_writeback(writebacks[1]),
            ),
            release_state=_string(release["state"]),
            release_generation=_integer(release["generation"]),
            release_rotation_writeback_completed=_boolean(release["rotation_writeback_completed"]),
            materialization_destruction_proven=_boolean(
                release["materialization_destruction_proven"]
            ),
            ambient_provider_credential_source_read=_boolean(
                credential_source["ambient_provider_credential_source_read"]
            ),
            project_credential_source_read=_boolean(
                credential_source["project_credential_source_read"]
            ),
            host_credential_source_mounted=_boolean(
                credential_source["host_credential_source_mounted"]
            ),
            project_credential_source_persisted=_boolean(
                credential_source["project_credential_source_persisted"]
            ),
            raw_credential_values_persisted_in_run_artifacts=_boolean(
                credential_source["raw_credential_values_persisted_in_run_artifacts"]
            ),
            canonical_evidence_sha256=_sha256(raw["canonical_evidence_sha256"]),
        )
    except (
        AttributeError,
        KeyError,
        OverflowError,
        TypeError,
        ValueError,
    ):
        raise ValueError("project OAuth lifecycle evidence is invalid") from None


def _parse_attempt_writeback(
    value: object,
) -> ProjectOAuthAttemptWritebackEvidence:
    raw = _exact_object(
        value,
        {field.name for field in fields(ProjectOAuthAttemptWritebackEvidence)},
    )
    return ProjectOAuthAttemptWritebackEvidence(
        attempt_id=_string(raw["attempt_id"]),
        registration_context_sha256=_sha256(raw["registration_context_sha256"]),
        registered_value_count=_integer(raw["registered_value_count"]),
        generation=_integer(raw["generation"]),
        state=_string(raw["state"]),
        rotation_writeback_completed=_boolean(raw["rotation_writeback_completed"]),
        after_agent_process_stop=_boolean(raw["after_agent_process_stop"]),
        before_agent_phase_seal=_boolean(raw["before_agent_phase_seal"]),
    )


def _record_payload(value: object) -> dict[str, object]:
    return {field.name: getattr(value, field.name) for field in fields(value)}


def _exact_object(value: object, expected: set[str]) -> dict[str, object]:
    if type(value) is not dict or set(value) != expected:
        raise ValueError
    return value


def _exact_list(value: object, length: int) -> list[object]:
    if type(value) is not list or len(value) != length:
        raise ValueError
    return value


def _string(value: object) -> str:
    if type(value) is not str:
        raise ValueError
    return value


def _sha256(value: object) -> str:
    parsed = _string(value)
    if _SHA256.fullmatch(parsed) is None:
        raise ValueError
    return parsed


def _boolean(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError
    return value


def _integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError
    return value


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
