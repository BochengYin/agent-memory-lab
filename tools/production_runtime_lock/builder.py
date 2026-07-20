"""Build one runtime lock only from canonical sanitized evidence and typed contracts."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Never

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER,
)
from agent_memory_lab.cli.production_runtime_lock import (
    CoreV1Batch1ProductionRuntimeEvidence,
    serialize_core_v1_batch_1_production_runtime_lock,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
    ContainerDependencyVersion,
    ContainerImageAdmissionRequest,
    ContainerImageRole,
    ContainerToolArtifact,
)
from agent_memory_lab.execution.provider_hook_live_evidence import (
    parse_provider_hook_live_result,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_live_evidence import (  # noqa: E501
    parse_claude_ready_reuse_live_result,
)
from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_live_evidence import (  # noqa: E501
    parse_codex_ready_reuse_live_result,
)
from tools.production_runtime_image.build import compute_harness_source_sha256
from tools.production_runtime_image.constants import (
    RAW_TOOL_PATH,
    TARGET_PLATFORM,
)
from tools.production_runtime_image.lock import (
    ProductionImageLock,
    parse_production_image_lock,
)
from tools.production_runtime_lock.oauth_binding import (
    build_oauth_feasibility_runtime_binding,
)

_CLAUDE_LIVE_SCHEMA_V1 = "agent-memory-lab.claude-oauth-refresh-live/v1"
_CLAUDE_LIVE_SCHEMA_V2 = "agent-memory-lab.claude-oauth-refresh-live/v2"
_CLAUDE_LIVE_SCHEMA_V3 = "agent-memory-lab.claude-oauth-refresh-live/v3"
_CLAUDE_LIVE_SCHEMA_V4 = "agent-memory-lab.claude-oauth-refresh-live/v4"
_CODEX_LIVE_SCHEMA_V1 = "agent-memory-lab.codex-declared-gateways-refresh-live/v1"
_CODEX_LIVE_SCHEMA_V2 = "agent-memory-lab.codex-declared-gateways-refresh-live/v2"
_IMAGE_ADMISSION_SCHEMA_VERSION = "agent-memory-lab.production-image-admission/v1"
_MAXIMUM_EVIDENCE_BYTES = 1024 * 1024
_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_DIGEST_REFERENCE = re.compile(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_IMAGE_ADMISSION_FIELDS = {
    "schema_version",
    "agent_image_reference",
    "agent_image_content_id",
    "evaluator_image_reference",
    "evaluator_image_content_id",
    "platform",
    "agent_node_version",
    "evaluator_node_not_installed",
}
_IMAGE_MANIFEST_FIELDS = {
    "schema_version",
    "python_version",
    "node",
    "cli_versions",
    "dependency_versions",
    "tools",
}


class ProductionRuntimeLockGate(StrEnum):
    """Stable reasons deterministic runtime-lock construction stopped."""

    INPUT_UNAVAILABLE = "input_unavailable"
    EVIDENCE_INVALID = "evidence_invalid"
    EVIDENCE_NOT_CANONICAL = "evidence_not_canonical"
    CLAUDE_EVIDENCE_SCHEMA_INSUFFICIENT = "claude_evidence_schema_insufficient"
    EVIDENCE_INCONSISTENT = "evidence_inconsistent"


class ProductionRuntimeLockBuildError(ValueError):
    """A sanitized build gate that never includes retained provider output."""

    def __init__(
        self,
        gate: ProductionRuntimeLockGate,
        *,
        evidence_ids: tuple[str, ...],
    ) -> None:
        if type(gate) is not ProductionRuntimeLockGate:
            raise TypeError("gate must be a ProductionRuntimeLockGate")
        if (
            type(evidence_ids) is not tuple
            or not evidence_ids
            or any(type(value) is not str or not value for value in evidence_ids)
        ):
            raise TypeError("evidence_ids must contain non-empty strings")
        self.gate = gate
        self.evidence_ids = evidence_ids
        super().__init__(f"production runtime lock gate {gate.value}: " + ", ".join(evidence_ids))


@dataclass(frozen=True)
class CoreV1Batch1RuntimeLockInputs:
    """Existing local evidence files required for one deterministic lock."""

    claude_declared_gateway_result: Path
    codex_declared_gateway_result: Path
    provider_hook_live_result: Path
    production_image_admission_result: Path
    production_image_lock: Path
    agent_image_admission_manifest: Path
    evaluator_image_admission_manifest: Path
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration

    def __post_init__(self) -> None:
        for name in (
            "claude_declared_gateway_result",
            "codex_declared_gateway_result",
            "provider_hook_live_result",
            "production_image_admission_result",
            "production_image_lock",
            "agent_image_admission_manifest",
            "evaluator_image_admission_manifest",
        ):
            if not isinstance(getattr(self, name), Path):
                raise TypeError(f"{name} must be a Path")
        if type(self.project_oauth_source) is not ProjectOAuthSourceRuntimeConfiguration:
            raise TypeError("project_oauth_source must be a ProjectOAuthSourceRuntimeConfiguration")


@dataclass(frozen=True)
class _ImageAdmissionEvidence:
    agent_reference: str
    agent_content_id: str
    evaluator_reference: str
    evaluator_content_id: str
    platform: str
    agent_node_version: str


@dataclass(frozen=True)
class _ImageLockOAuthBindingFields:
    provider_base_image: str
    harness_source_sha256: str
    target_platform: str


def build_core_v1_batch_1_runtime_lock(
    inputs: CoreV1Batch1RuntimeLockInputs,
) -> bytes:
    """Return one canonical JSON line or stop at a typed evidence gate."""

    if type(inputs) is not CoreV1Batch1RuntimeLockInputs:
        raise TypeError("inputs must be CoreV1Batch1RuntimeLockInputs")
    claude_bytes, claude = _load_canonical_json_line(
        inputs.claude_declared_gateway_result,
        evidence_id="claude-declared-gateways-oauth-refresh",
    )
    schema_version = claude.get("schema_version")
    if schema_version in {
        _CLAUDE_LIVE_SCHEMA_V1,
        _CLAUDE_LIVE_SCHEMA_V2,
        _CLAUDE_LIVE_SCHEMA_V3,
        _CLAUDE_LIVE_SCHEMA_V4,
    }:
        raise ProductionRuntimeLockBuildError(
            ProductionRuntimeLockGate.CLAUDE_EVIDENCE_SCHEMA_INSUFFICIENT,
            evidence_ids=("claude-declared-gateways-oauth-refresh",),
        )
    if (
        schema_version
        != OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[AgentProvider.CLAUDE_CODE]
    ):
        _invalid("claude-declared-gateways-oauth-refresh")
    try:
        claude_result = parse_claude_ready_reuse_live_result(claude_bytes)
    except ValueError:
        _invalid("claude-declared-gateways-oauth-refresh")

    codex_bytes, codex = _load_canonical_json_line(
        inputs.codex_declared_gateway_result,
        evidence_id="codex-declared-gateways-oauth-refresh",
    )
    codex_schema_version = codex.get("schema_version")
    if (
        codex_schema_version in {_CODEX_LIVE_SCHEMA_V1, _CODEX_LIVE_SCHEMA_V2}
        or codex_schema_version
        != OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[AgentProvider.CODEX]
    ):
        _invalid("codex-declared-gateways-oauth-refresh")
    try:
        codex_result = parse_codex_ready_reuse_live_result(codex_bytes)
    except ValueError:
        _invalid("codex-declared-gateways-oauth-refresh")

    hook_bytes, _ = _load_canonical_json_line(
        inputs.provider_hook_live_result,
        evidence_id="provider-native-hook-live-result",
    )
    try:
        parse_provider_hook_live_result(hook_bytes)
    except ValueError:
        _invalid("provider-native-hook-live-result")

    _, image_admission_raw = _load_canonical_json_line(
        inputs.production_image_admission_result,
        evidence_id="production-image-admission",
    )
    image_admission = _parse_image_admission(image_admission_raw)
    image_lock = _load_authoritative_json(
        inputs.production_image_lock,
        evidence_id="production-image-lock",
    )
    _require_current_harness_source(image_lock)
    agent_manifest = _load_authoritative_json(
        inputs.agent_image_admission_manifest,
        evidence_id="agent-image-admission-manifest",
    )
    evaluator_manifest = _load_authoritative_json(
        inputs.evaluator_image_admission_manifest,
        evidence_id="evaluator-image-admission-manifest",
    )
    agent_request, evaluator_request = _build_image_requests(
        admission=image_admission,
        lock=image_lock,
        agent_manifest=agent_manifest,
        evaluator_manifest=evaluator_manifest,
    )
    oauth_binding_fields = _parse_image_lock_oauth_binding_fields(image_lock)
    agent_image_content_id = image_admission.agent_content_id
    expected_bindings = (
        build_oauth_feasibility_runtime_binding(
            provider=AgentProvider.CLAUDE_CODE,
            harness_source_sha256=(oauth_binding_fields.harness_source_sha256),
            agent_image_content_id=agent_image_content_id,
            platform=oauth_binding_fields.target_platform,
            cli_versions=agent_request.expected_cli_versions,
            project_oauth_source=inputs.project_oauth_source,
        ),
        build_oauth_feasibility_runtime_binding(
            provider=AgentProvider.CODEX,
            harness_source_sha256=(oauth_binding_fields.harness_source_sha256),
            agent_image_content_id=agent_image_content_id,
            platform=oauth_binding_fields.target_platform,
            cli_versions=agent_request.expected_cli_versions,
            project_oauth_source=inputs.project_oauth_source,
        ),
    )
    actual_bindings = (
        claude_result.runtime_binding,
        codex_result.runtime_binding,
    )
    if actual_bindings != expected_bindings:
        raise ProductionRuntimeLockBuildError(
            ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT,
            evidence_ids=(
                "claude-declared-gateways-oauth-refresh",
                "codex-declared-gateways-oauth-refresh",
                "production-image-lock",
                "agent-image-admission-manifest",
                "production-declared-gateway-profile",
                "production-credential-materializer-evidence",
            ),
        )
    try:
        return serialize_core_v1_batch_1_production_runtime_lock(
            CoreV1Batch1ProductionRuntimeEvidence(
                claude_declared_gateway_result=claude_bytes,
                codex_declared_gateway_result=codex_bytes,
                provider_hook_live_result=hook_bytes,
                oauth_feasibility_agent_image_content_id=(agent_image_content_id),
                harness_source_sha256=(oauth_binding_fields.harness_source_sha256),
                agent_image_request=agent_request,
                agent_image_content_id=image_admission.agent_content_id,
                evaluator_image_request=evaluator_request,
                evaluator_image_content_id=(image_admission.evaluator_content_id),
                project_oauth_source=inputs.project_oauth_source,
            )
        )
    except (KeyError, TypeError, ValueError):
        raise ProductionRuntimeLockBuildError(
            ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT,
            evidence_ids=(
                "provider-native-hook-live-result",
                "production-agent-image",
                "production-evaluator-image",
                "production-declared-gateway-profile",
                "production-execution-environment",
            ),
        ) from None


def validate_core_v1_batch_1_runtime_lock(
    serialized: bytes,
    inputs: CoreV1Batch1RuntimeLockInputs,
) -> None:
    """Require exact byte identity with the lock derived from the same inputs."""

    if type(serialized) is not bytes:
        raise TypeError("serialized must be bytes")
    expected = build_core_v1_batch_1_runtime_lock(inputs)
    if serialized != expected:
        raise ProductionRuntimeLockBuildError(
            ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT,
            evidence_ids=("core-v1-batch-1-production-v1",),
        )


def _parse_image_admission(
    value: dict[str, object],
) -> _ImageAdmissionEvidence:
    if (
        set(value) != _IMAGE_ADMISSION_FIELDS
        or value["schema_version"] != _IMAGE_ADMISSION_SCHEMA_VERSION
        or value["evaluator_node_not_installed"] is not True
    ):
        _invalid("production-image-admission")
    try:
        agent_reference = _digest_reference(value["agent_image_reference"])
        agent_content_id = _content_id(value["agent_image_content_id"])
        evaluator_reference = _digest_reference(value["evaluator_image_reference"])
        evaluator_content_id = _content_id(value["evaluator_image_content_id"])
        platform = _text(value["platform"])
        agent_node_version = _text(value["agent_node_version"])
    except (TypeError, ValueError):
        _invalid("production-image-admission")
    if (
        agent_reference.rsplit("@", maxsplit=1)[1] != agent_content_id
        or evaluator_reference.rsplit("@", maxsplit=1)[1] != evaluator_content_id
    ):
        raise ProductionRuntimeLockBuildError(
            ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT,
            evidence_ids=(
                "production-agent-image",
                "production-evaluator-image",
            ),
        )
    return _ImageAdmissionEvidence(
        agent_reference,
        agent_content_id,
        evaluator_reference,
        evaluator_content_id,
        platform,
        agent_node_version,
    )


def _build_image_requests(
    *,
    admission: _ImageAdmissionEvidence,
    lock: dict[str, object],
    agent_manifest: dict[str, object],
    evaluator_manifest: dict[str, object],
) -> tuple[
    ContainerImageAdmissionRequest,
    ContainerImageAdmissionRequest,
]:
    try:
        parsed_lock = _validate_image_lock(lock)
        agent = _parse_image_manifest(
            agent_manifest,
            expected_node=True,
        )
        evaluator = _parse_image_manifest(
            evaluator_manifest,
            expected_node=False,
        )
        if (
            admission.agent_content_id != parsed_lock.image_content_id
            or admission.evaluator_content_id != parsed_lock.evaluator_image_content_id
            or admission.platform != parsed_lock.target_platform
            or admission.platform != TARGET_PLATFORM
            or admission.agent_node_version != agent["node_version"]
            or agent["node_version"] is None
            or evaluator["node_version"] is not None
        ):
            raise ValueError
        tools = agent["tools"]
        if (
            len(tools) != 1
            or tools[0].executable != "aiwiki-toolkit"
            or tools[0].container_path != RAW_TOOL_PATH
            or tools[0].content_sha256 != parsed_lock.ai_wiki_artifact_sha256
            or tools[0].version != parsed_lock.ai_wiki_version
            or tools[0].source_revision != parsed_lock.ai_wiki_commit
        ):
            raise ValueError
        agent_request = ContainerImageAdmissionRequest(
            image_reference=admission.agent_reference,
            expected_platform=admission.platform,
            expected_python_version=agent["python_version"],
            expected_node_version=agent["node_version"],
            expected_cli_versions=agent["cli_versions"],
            expected_dependency_versions=agent["dependency_versions"],
            expected_tools=tools,
            image_role=ContainerImageRole.AGENT,
        )
        evaluator_request = ContainerImageAdmissionRequest(
            image_reference=admission.evaluator_reference,
            expected_platform=admission.platform,
            expected_python_version=evaluator["python_version"],
            expected_node_version=None,
            expected_cli_versions=evaluator["cli_versions"],
            expected_dependency_versions=evaluator["dependency_versions"],
            expected_tools=evaluator["tools"],
            image_role=ContainerImageRole.EVALUATOR,
        )
    except (KeyError, TypeError, ValueError):
        raise ProductionRuntimeLockBuildError(
            ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT,
            evidence_ids=(
                "production-agent-image",
                "production-evaluator-image",
            ),
        ) from None
    return agent_request, evaluator_request


def _validate_image_lock(
    lock: dict[str, object],
) -> ProductionImageLock:
    try:
        return parse_production_image_lock(lock)
    except RuntimeError:
        raise ValueError from None


def _parse_image_lock_oauth_binding_fields(
    lock: dict[str, object],
) -> _ImageLockOAuthBindingFields:
    parsed = _validate_image_lock(lock)
    return _ImageLockOAuthBindingFields(
        provider_base_image=parsed.provider_base_image,
        harness_source_sha256=parsed.harness_source_sha256,
        target_platform=parsed.target_platform,
    )


def _require_current_harness_source(lock: dict[str, object]) -> None:
    try:
        locked = _validate_image_lock(lock).harness_source_sha256
        current = compute_harness_source_sha256()
    except (KeyError, OSError, TypeError, ValueError):
        raise ProductionRuntimeLockBuildError(
            ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT,
            evidence_ids=("production-image-lock",),
        ) from None
    if locked != current:
        raise ProductionRuntimeLockBuildError(
            ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT,
            evidence_ids=("production-image-lock",),
        )


def _parse_image_manifest(
    value: dict[str, object],
    *,
    expected_node: bool,
) -> dict[str, object]:
    if set(value) != _IMAGE_MANIFEST_FIELDS or value["schema_version"] != 1:
        raise ValueError
    python_version = _text(value["python_version"])
    node = value["node"]
    if expected_node:
        if (
            type(node) is not dict
            or set(node) != {"executable_path", "version"}
            or node["executable_path"] != "/usr/local/bin/node"
        ):
            raise ValueError
        node_version: str | None = _text(node["version"])
    else:
        if node is not None:
            raise ValueError
        node_version = None
    cli_values = _list(value["cli_versions"])
    cli_versions = tuple(
        ContainerCliVersion(
            cli_id=_text(
                _exact_object(
                    item,
                    {"cli_id", "executable_path", "version"},
                )["cli_id"]
            ),
            executable_path=PurePosixPath(_text(item["executable_path"])),
            version=_text(item["version"]),
        )
        for item in cli_values
    )
    dependency_values = _list(value["dependency_versions"])
    dependency_versions = tuple(
        ContainerDependencyVersion(
            name=_text(_exact_object(item, {"name", "version"})["name"]),
            version=_text(item["version"]),
        )
        for item in dependency_values
    )
    tool_values = _list(value["tools"])
    tools = tuple(
        ContainerToolArtifact(
            executable=_text(
                _exact_object(
                    item,
                    {
                        "executable",
                        "container_path",
                        "content_sha256",
                        "version",
                        "source_revision",
                    },
                )["executable"]
            ),
            container_path=PurePosixPath(_text(item["container_path"])),
            content_sha256=_sha256(item["content_sha256"]),
            version=_text(item["version"]),
            source_revision=_text(item["source_revision"]),
        )
        for item in tool_values
    )
    if (
        tuple(value.cli_id for value in cli_versions)
        != tuple(sorted(value.cli_id for value in cli_versions))
        or tuple(value.name for value in dependency_versions)
        != tuple(sorted(value.name for value in dependency_versions))
        or tuple(value.executable for value in tools)
        != tuple(sorted(value.executable for value in tools))
    ):
        raise ValueError
    return {
        "python_version": python_version,
        "node_version": node_version,
        "cli_versions": cli_versions,
        "dependency_versions": dependency_versions,
        "tools": tools,
    }


def _load_canonical_json_line(
    path: Path,
    *,
    evidence_id: str,
) -> tuple[bytes, dict[str, object]]:
    serialized = _read(path, evidence_id=evidence_id)
    try:
        value = _decode_json(serialized)
        if type(value) is not dict:
            raise ValueError
        canonical = _canonical_json(value) + b"\n"
    except (
        UnicodeError,
        ValueError,
        TypeError,
        json.JSONDecodeError,
        OverflowError,
    ):
        _invalid(evidence_id)
    if serialized != canonical:
        raise ProductionRuntimeLockBuildError(
            ProductionRuntimeLockGate.EVIDENCE_NOT_CANONICAL,
            evidence_ids=(evidence_id,),
        )
    return serialized, value


def _load_authoritative_json(
    path: Path,
    *,
    evidence_id: str,
) -> dict[str, object]:
    serialized = _read(path, evidence_id=evidence_id)
    try:
        value = _decode_json(serialized)
        if type(value) is not dict:
            raise ValueError
    except (
        UnicodeError,
        ValueError,
        TypeError,
        json.JSONDecodeError,
        OverflowError,
    ):
        _invalid(evidence_id)
    return value


def _read(path: Path, *, evidence_id: str) -> bytes:
    try:
        serialized = path.read_bytes()
    except OSError:
        raise ProductionRuntimeLockBuildError(
            ProductionRuntimeLockGate.INPUT_UNAVAILABLE,
            evidence_ids=(evidence_id,),
        ) from None
    if not serialized or len(serialized) > _MAXIMUM_EVIDENCE_BYTES:
        _invalid(evidence_id)
    return serialized


def _decode_json(serialized: bytes) -> object:
    return json.loads(
        serialized,
        object_pairs_hook=_unique_object,
        parse_constant=_reject_json_constant,
    )


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _exact_object(
    value: object,
    fields: set[str],
) -> dict[str, object]:
    if type(value) is not dict or set(value) != fields:
        raise ValueError
    return value


def _list(value: object) -> list[dict[str, object]]:
    if type(value) is not list or any(type(item) is not dict for item in value):
        raise ValueError
    return value


def _text(value: object) -> str:
    if type(value) is not str or not value or "\x00" in value:
        raise ValueError
    return value


def _sha256(value: object) -> str:
    text = _text(value)
    if _SHA256.fullmatch(text) is None:
        raise ValueError
    return text


def _content_id(value: object) -> str:
    text = _text(value)
    if _CONTENT_ID.fullmatch(text) is None:
        raise ValueError
    return text


def _digest_reference(value: object) -> str:
    text = _text(value)
    if _DIGEST_REFERENCE.fullmatch(text) is None:
        raise ValueError
    return text


def _invalid(*evidence_ids: str) -> Never:
    raise ProductionRuntimeLockBuildError(
        ProductionRuntimeLockGate.EVIDENCE_INVALID,
        evidence_ids=tuple(evidence_ids),
    )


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
