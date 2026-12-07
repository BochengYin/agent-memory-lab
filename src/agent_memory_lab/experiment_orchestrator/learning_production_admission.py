"""Exact, fresh admission for provider-backed learning-v1 execution.

The credential-free :class:`LearningProtocolManifest` remains execution-neutral.
This wrapper admits production only when the exact protocol bytes, frozen image
commitments, cancellable adapters, and phase-specific live evidence all agree.
It still cannot authorize a formal score.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    LearningProtocolManifest,
    LearningScheduleScope,
    decode_learning_protocol_manifest,
    encode_learning_protocol_manifest,
)
from agent_memory_lab.models.learning_production import (
    LEARNING_FRESH_RUNTIME_EVIDENCE_SCHEMA_VERSION,
    LearningFreshRuntimeEvidence,
    LearningFreshRuntimeEvidenceCommitment,
    LearningProductionAgentAdapterBinding,
    LearningProductionExecutionAdapterBinding,
    LearningProductionEvaluatorAdapterBinding,
    decode_learning_fresh_runtime_evidence,
    encode_learning_fresh_runtime_evidence,
    learning_fresh_runtime_evidence_payload,
)
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256,
    require_positive_integer,
)

LEARNING_PRODUCTION_MANIFEST_SCHEMA_VERSION = 2
_MAX_PRODUCTION_MANIFEST_BYTES = 64 * 1024 * 1024


def _utc_seconds(name: str, value: datetime) -> datetime:
    if type(value) is not datetime or value.tzinfo is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    normalized = value.astimezone(UTC)
    if normalized.microsecond:
        raise ValueError(f"{name} must use whole-second precision")
    return normalized


def _format_utc(value: datetime) -> str:
    return _utc_seconds("UTC timestamp", value).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(name: str, value: object) -> datetime:
    if type(value) is not str:
        raise ValueError(f"{name} must be an RFC3339 UTC string")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as error:
        raise ValueError(f"{name} must be an RFC3339 UTC string") from error


@dataclass(frozen=True)
class LearningProductionManifest:
    schema_version: int
    protocol_manifest: LearningProtocolManifest
    protocol_manifest_source_sha256: str
    protocol_manifest_source_byte_count: int
    created_at_utc: datetime
    agent_adapters: tuple[LearningProductionAgentAdapterBinding, ...]
    evaluator_adapter: LearningProductionEvaluatorAdapterBinding
    execution_adapter: LearningProductionExecutionAdapterBinding
    fresh_runtime_evidence: tuple[LearningFreshRuntimeEvidenceCommitment, ...]
    formal_score_allowed: bool = False

    def __post_init__(self) -> None:
        if self.schema_version != LEARNING_PRODUCTION_MANIFEST_SCHEMA_VERSION:
            raise ValueError("unsupported learning production manifest schema")
        if type(self.protocol_manifest) is not LearningProtocolManifest:
            raise ValueError("protocol_manifest must be a LearningProtocolManifest")
        if self.protocol_manifest.schedule_scope is not LearningScheduleScope.FULL_DECLARED_MATRIX:
            raise ValueError("production learning requires the full declared matrix")
        if not self.protocol_manifest.phase_runtime_profiles_declared:
            raise ValueError("production learning requires all phase runtime profiles")
        protocol_bytes = encode_learning_protocol_manifest(self.protocol_manifest)
        require_lowercase_sha256(
            "protocol_manifest_source_sha256",
            self.protocol_manifest_source_sha256,
        )
        require_positive_integer(
            "protocol_manifest_source_byte_count",
            self.protocol_manifest_source_byte_count,
        )
        if (
            hashlib.sha256(protocol_bytes).hexdigest() != self.protocol_manifest_source_sha256
            or len(protocol_bytes) != self.protocol_manifest_source_byte_count
        ):
            raise ValueError("protocol manifest source seal drifted")
        created = _utc_seconds("created_at_utc", self.created_at_utc)
        if type(self.agent_adapters) is not tuple or any(
            type(item) is not LearningProductionAgentAdapterBinding for item in self.agent_adapters
        ):
            raise ValueError("agent adapters must contain exact bindings")
        adapter_agents = tuple(item.coding_agent_id for item in self.agent_adapters)
        if adapter_agents != self.protocol_manifest.coding_agent_ids:
            raise ValueError("agent adapter bindings must exactly cover declared agents")
        if type(self.evaluator_adapter) is not LearningProductionEvaluatorAdapterBinding:
            raise ValueError("evaluator_adapter must be an exact binding")
        if len(self.evaluator_adapter.evaluator_image_sha256s) != 12:
            raise ValueError("learning-v1 requires all 12 frozen evaluator image commitments")
        if type(self.execution_adapter) is not LearningProductionExecutionAdapterBinding:
            raise ValueError("execution_adapter must be an exact binding")
        if type(self.fresh_runtime_evidence) is not tuple or any(
            type(item) is not LearningFreshRuntimeEvidenceCommitment
            for item in self.fresh_runtime_evidence
        ):
            raise ValueError("fresh runtime evidence must contain exact commitments")
        expected_keys = tuple(
            (agent, phase)
            for agent in self.protocol_manifest.coding_agent_ids
            for phase in LearningWorkPhase
        )
        evidence_keys = tuple(
            (item.evidence.coding_agent_id, item.evidence.phase)
            for item in self.fresh_runtime_evidence
        )
        if evidence_keys != expected_keys:
            raise ValueError("fresh runtime evidence must exactly cover every agent phase")
        lanes = {lane.coding_agent_id: lane for lane in self.protocol_manifest.lane_protocol.lanes}
        bindings = {
            binding.coding_agent_id: binding for binding in self.protocol_manifest.runtime_bindings
        }
        for commitment in self.fresh_runtime_evidence:
            evidence = commitment.evidence
            adapter = next(
                item
                for item in self.agent_adapters
                if item.coding_agent_id == evidence.coding_agent_id
            )
            profile = bindings[evidence.coding_agent_id].profile_for(evidence.phase)
            lane = lanes[evidence.coding_agent_id]
            if evidence.provider_id != lane.provider_id:
                raise ValueError("fresh runtime evidence provider drifted from its lane")
            if (
                evidence.requested_model_id != profile.requested_model_id
                or evidence.resolved_model_id != profile.resolved_model_id
                or evidence.reasoning_effort is not profile.reasoning_effort
                or evidence.absolute_timeout_seconds != profile.absolute_timeout_seconds
                or evidence.no_progress_timeout_seconds != profile.no_progress_timeout_seconds
                or evidence.invocation_profile_sha256 != profile.invocation_profile_sha256
                or commitment.source_sha256 != profile.live_evidence_sha256
            ):
                raise ValueError("fresh runtime evidence drifted from the phase profile")
            expected_adapter_sha256 = (
                adapter.diagnostic_handle_adapter_sha256
                if evidence.phase is LearningWorkPhase.DIAGNOSTIC
                else adapter.capture_operation_adapter_sha256
            )
            if evidence.adapter_profile_sha256 != expected_adapter_sha256:
                raise ValueError("fresh runtime evidence adapter profile drifted")
            if (
                evidence.gateway_sidecar_source_sha256
                != self.execution_adapter.gateway_sidecar_source_sha256
            ):
                raise ValueError("fresh runtime evidence gateway sidecar drifted")
            if evidence.collected_at_utc.astimezone(UTC) > created:
                raise ValueError("production manifest predates its fresh runtime evidence")
        image_hashes = {item.evidence.agent_image_sha256 for item in self.fresh_runtime_evidence}
        if len(image_hashes) != 1:
            raise ValueError("agent phases must bind the same frozen production image")
        if type(self.formal_score_allowed) is not bool or self.formal_score_allowed:
            raise ValueError("learning production admission cannot authorize a formal score")

    @property
    def production_execution_admitted(self) -> bool:
        return True


def build_learning_production_manifest(
    *,
    protocol_manifest_bytes: bytes,
    agent_adapters: tuple[LearningProductionAgentAdapterBinding, ...],
    evaluator_adapter: LearningProductionEvaluatorAdapterBinding,
    execution_adapter: LearningProductionExecutionAdapterBinding,
    fresh_runtime_evidence_bytes: tuple[bytes, ...],
    created_at_utc: datetime,
    now_utc: datetime,
) -> LearningProductionManifest:
    if type(protocol_manifest_bytes) is not bytes:
        raise ValueError("protocol_manifest_bytes must be exact bytes")
    protocol = decode_learning_protocol_manifest(protocol_manifest_bytes)
    commitments = tuple(
        LearningFreshRuntimeEvidenceCommitment(
            evidence=decode_learning_fresh_runtime_evidence(encoded),
            source_sha256=hashlib.sha256(encoded).hexdigest(),
            source_byte_count=len(encoded),
        )
        for encoded in fresh_runtime_evidence_bytes
    )
    manifest = LearningProductionManifest(
        schema_version=LEARNING_PRODUCTION_MANIFEST_SCHEMA_VERSION,
        protocol_manifest=protocol,
        protocol_manifest_source_sha256=hashlib.sha256(protocol_manifest_bytes).hexdigest(),
        protocol_manifest_source_byte_count=len(protocol_manifest_bytes),
        created_at_utc=created_at_utc,
        agent_adapters=agent_adapters,
        evaluator_adapter=evaluator_adapter,
        execution_adapter=execution_adapter,
        fresh_runtime_evidence=commitments,
    )
    return require_current_learning_production_admission(manifest, now_utc=now_utc)


def require_current_learning_production_admission(
    manifest: LearningProductionManifest,
    *,
    now_utc: datetime,
) -> LearningProductionManifest:
    if type(manifest) is not LearningProductionManifest:
        raise ValueError("manifest must be a LearningProductionManifest")
    now = _utc_seconds("now_utc", now_utc)
    created = manifest.created_at_utc.astimezone(UTC)
    if created > now:
        raise ValueError("production manifest creation time is in the future")
    for commitment in manifest.fresh_runtime_evidence:
        try:
            commitment.evidence.require_current(now_utc=now)
        except ValueError as error:
            raise ValueError("fresh runtime evidence is not current") from error
    return manifest


def _production_manifest_payload(
    manifest: LearningProductionManifest,
) -> dict[str, object]:
    protocol = json.loads(encode_learning_protocol_manifest(manifest.protocol_manifest))
    return {
        "schema_version": manifest.schema_version,
        "protocol_manifest": protocol,
        "protocol_manifest_source": {
            "sha256": manifest.protocol_manifest_source_sha256,
            "byte_count": manifest.protocol_manifest_source_byte_count,
        },
        "created_at_utc": _format_utc(manifest.created_at_utc),
        "agent_adapters": [
            {
                "coding_agent_id": item.coding_agent_id,
                "diagnostic_handle_adapter_id": item.diagnostic_handle_adapter_id,
                "diagnostic_handle_adapter_sha256": (item.diagnostic_handle_adapter_sha256),
                "capture_operation_adapter_id": item.capture_operation_adapter_id,
                "capture_operation_adapter_sha256": (item.capture_operation_adapter_sha256),
                "capture_workspace_adapter_id": item.capture_workspace_adapter_id,
                "capture_workspace_adapter_sha256": (item.capture_workspace_adapter_sha256),
                "session_close_adapter_id": item.session_close_adapter_id,
                "session_close_adapter_sha256": item.session_close_adapter_sha256,
            }
            for item in manifest.agent_adapters
        ],
        "evaluator_adapter": {
            "evaluator_adapter_id": manifest.evaluator_adapter.evaluator_adapter_id,
            "evaluator_adapter_sha256": (manifest.evaluator_adapter.evaluator_adapter_sha256),
            "evaluator_catalog_sha256": (manifest.evaluator_adapter.evaluator_catalog_sha256),
            "evaluator_image_sha256s": list(manifest.evaluator_adapter.evaluator_image_sha256s),
        },
        "execution_adapter": {
            "position_source_adapter_id": (manifest.execution_adapter.position_source_adapter_id),
            "position_source_adapter_sha256": (
                manifest.execution_adapter.position_source_adapter_sha256
            ),
            "environment_factory_adapter_id": (
                manifest.execution_adapter.environment_factory_adapter_id
            ),
            "environment_factory_adapter_sha256": (
                manifest.execution_adapter.environment_factory_adapter_sha256
            ),
            "gateway_sidecar_source_sha256": (
                manifest.execution_adapter.gateway_sidecar_source_sha256
            ),
            "dispatcher_adapter_id": manifest.execution_adapter.dispatcher_adapter_id,
            "dispatcher_adapter_sha256": (manifest.execution_adapter.dispatcher_adapter_sha256),
            "artifact_writer_adapter_id": (manifest.execution_adapter.artifact_writer_adapter_id),
            "artifact_writer_adapter_sha256": (
                manifest.execution_adapter.artifact_writer_adapter_sha256
            ),
            "transient_cleanup_adapter_id": (
                manifest.execution_adapter.transient_cleanup_adapter_id
            ),
            "transient_cleanup_adapter_sha256": (
                manifest.execution_adapter.transient_cleanup_adapter_sha256
            ),
        },
        "fresh_runtime_evidence": [
            {
                "evidence": learning_fresh_runtime_evidence_payload(item.evidence),
                "source_sha256": item.source_sha256,
                "source_byte_count": item.source_byte_count,
            }
            for item in manifest.fresh_runtime_evidence
        ],
        "production_execution_admitted": True,
        "formal_score_allowed": False,
    }


def encode_learning_production_manifest(manifest: LearningProductionManifest) -> bytes:
    if type(manifest) is not LearningProductionManifest:
        raise TypeError("manifest must be a LearningProductionManifest")
    return (
        json.dumps(
            _production_manifest_payload(manifest),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def decode_learning_production_manifest(encoded: bytes) -> LearningProductionManifest:
    if type(encoded) is not bytes or not encoded or len(encoded) > _MAX_PRODUCTION_MANIFEST_BYTES:
        raise ValueError("learning production manifest bytes are invalid")
    try:
        raw = json.loads(
            encoded.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_raise(f"non-finite JSON number: {value}")),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError("learning production manifest JSON is invalid") from error
    root = _mapping(raw, "production manifest")
    _exact_fields(
        root,
        {
            "schema_version",
            "protocol_manifest",
            "protocol_manifest_source",
            "created_at_utc",
            "agent_adapters",
            "evaluator_adapter",
            "execution_adapter",
            "fresh_runtime_evidence",
            "production_execution_admitted",
            "formal_score_allowed",
        },
        "production manifest",
    )
    if root["production_execution_admitted"] is not True:
        raise ValueError("production execution admission must be true")
    if root["formal_score_allowed"] is not False:
        raise ValueError("formal score permission must remain false")
    protocol_object = _mapping(root["protocol_manifest"], "protocol_manifest")
    protocol_bytes = (
        json.dumps(
            protocol_object,
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    protocol = decode_learning_protocol_manifest(protocol_bytes)
    source = _mapping(root["protocol_manifest_source"], "protocol_manifest_source")
    _exact_fields(source, {"sha256", "byte_count"}, "protocol_manifest_source")
    agent_adapters = tuple(
        _decode_agent_adapter(item) for item in _list(root["agent_adapters"], "agent_adapters")
    )
    evaluator_adapter = _decode_evaluator_adapter(root["evaluator_adapter"])
    execution_adapter = _decode_execution_adapter(root["execution_adapter"])
    evidence = tuple(
        _decode_evidence_commitment(item)
        for item in _list(root["fresh_runtime_evidence"], "fresh_runtime_evidence")
    )
    manifest = LearningProductionManifest(
        schema_version=_integer(root["schema_version"], "schema_version"),
        protocol_manifest=protocol,
        protocol_manifest_source_sha256=_string(source["sha256"], "sha256"),
        protocol_manifest_source_byte_count=_integer(
            source["byte_count"],
            "byte_count",
        ),
        created_at_utc=_parse_utc("created_at_utc", root["created_at_utc"]),
        agent_adapters=agent_adapters,
        evaluator_adapter=evaluator_adapter,
        execution_adapter=execution_adapter,
        fresh_runtime_evidence=evidence,
    )
    if encode_learning_production_manifest(manifest) != encoded:
        raise ValueError("learning production manifest bytes are not canonical")
    return manifest


def _decode_agent_adapter(value: object) -> LearningProductionAgentAdapterBinding:
    raw = _mapping(value, "agent adapter")
    fields = {
        "coding_agent_id",
        "diagnostic_handle_adapter_id",
        "diagnostic_handle_adapter_sha256",
        "capture_operation_adapter_id",
        "capture_operation_adapter_sha256",
        "capture_workspace_adapter_id",
        "capture_workspace_adapter_sha256",
        "session_close_adapter_id",
        "session_close_adapter_sha256",
    }
    _exact_fields(raw, fields, "agent adapter")
    return LearningProductionAgentAdapterBinding(
        **{name: _string(raw[name], name) for name in fields}
    )


def _decode_evaluator_adapter(value: object) -> LearningProductionEvaluatorAdapterBinding:
    raw = _mapping(value, "evaluator adapter")
    _exact_fields(
        raw,
        {
            "evaluator_adapter_id",
            "evaluator_adapter_sha256",
            "evaluator_catalog_sha256",
            "evaluator_image_sha256s",
        },
        "evaluator adapter",
    )
    return LearningProductionEvaluatorAdapterBinding(
        evaluator_adapter_id=_string(
            raw["evaluator_adapter_id"],
            "evaluator_adapter_id",
        ),
        evaluator_adapter_sha256=_string(
            raw["evaluator_adapter_sha256"],
            "evaluator_adapter_sha256",
        ),
        evaluator_catalog_sha256=_string(
            raw["evaluator_catalog_sha256"],
            "evaluator_catalog_sha256",
        ),
        evaluator_image_sha256s=tuple(
            _string(item, "evaluator_image_sha256")
            for item in _list(
                raw["evaluator_image_sha256s"],
                "evaluator_image_sha256s",
            )
        ),
    )


def _decode_execution_adapter(
    value: object,
) -> LearningProductionExecutionAdapterBinding:
    raw = _mapping(value, "execution adapter")
    fields = {
        "position_source_adapter_id",
        "position_source_adapter_sha256",
        "environment_factory_adapter_id",
        "environment_factory_adapter_sha256",
        "gateway_sidecar_source_sha256",
        "dispatcher_adapter_id",
        "dispatcher_adapter_sha256",
        "artifact_writer_adapter_id",
        "artifact_writer_adapter_sha256",
        "transient_cleanup_adapter_id",
        "transient_cleanup_adapter_sha256",
    }
    _exact_fields(raw, fields, "execution adapter")
    return LearningProductionExecutionAdapterBinding(
        **{name: _string(raw[name], name) for name in fields}
    )


def _decode_evidence_commitment(
    value: object,
) -> LearningFreshRuntimeEvidenceCommitment:
    raw = _mapping(value, "fresh runtime evidence commitment")
    _exact_fields(
        raw,
        {"evidence", "source_sha256", "source_byte_count"},
        "fresh runtime evidence commitment",
    )
    evidence_object = _mapping(raw["evidence"], "fresh runtime evidence")
    evidence_bytes = (
        json.dumps(
            evidence_object,
            sort_keys=True,
            indent=2,
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("ascii")
    evidence = decode_learning_fresh_runtime_evidence(evidence_bytes)
    return LearningFreshRuntimeEvidenceCommitment(
        evidence=evidence,
        source_sha256=_string(raw["source_sha256"], "source_sha256"),
        source_byte_count=_integer(raw["source_byte_count"], "source_byte_count"),
    )


def _mapping(value: object, name: str) -> dict[str, object]:
    if type(value) is not dict:
        raise ValueError(f"{name} must be an object")
    return value


def _list(value: object, name: str) -> list[object]:
    if type(value) is not list:
        raise ValueError(f"{name} must be a list")
    return value


def _exact_fields(value: dict[str, object], expected: set[str], name: str) -> None:
    if set(value) != expected:
        raise ValueError(f"{name} fields are invalid")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _raise(message: str) -> None:
    raise ValueError(message)


def _string(value: object, name: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{name} must be a string")
    return value


def _integer(value: object, name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    return value
