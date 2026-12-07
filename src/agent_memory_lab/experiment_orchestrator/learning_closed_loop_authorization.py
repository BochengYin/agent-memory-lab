"""One exact authorization for bounded learning-v1 repair-and-rerun loops.

The grant intentionally does not weaken the dispatcher's inner exact-manifest
authorization.  It projects every experiment-semantic field into a stable
scope, permits only fresh-evidence and current-adapter rotation, and returns the
SHA-256 of the exact admitted production manifest for the existing dispatcher.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime

from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    encode_learning_protocol_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_production_admission import (
    LearningProductionManifest,
    decode_learning_production_manifest,
    require_current_learning_production_admission,
)
from agent_memory_lab.models.learning_validation import require_lowercase_sha256
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.memory import validate_stable_identifier


LEARNING_CLOSED_LOOP_AUTHORIZATION_SCHEMA_VERSION = 2
_MAX_AUTHORIZATION_BYTES = 1024 * 1024


@dataclass(frozen=True)
class LearningClosedLoopRuntimeProfile:
    """Secret-free provider/model semantics authorized before a live probe."""

    coding_agent_id: str
    provider_id: str
    phase: LearningWorkPhase
    requested_model_id: str
    resolved_model_id: str
    model_request_parameters_sha256: str

    def __post_init__(self) -> None:
        for name in (
            "coding_agent_id",
            "provider_id",
            "requested_model_id",
            "resolved_model_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        if type(self.phase) is not LearningWorkPhase:
            raise ValueError("phase must be a LearningWorkPhase")
        require_lowercase_sha256(
            "model_request_parameters_sha256",
            self.model_request_parameters_sha256,
        )


@dataclass(frozen=True)
class LearningClosedLoopAuthorization:
    """Fail-closed authority for one immutable production experiment scope."""

    schema_version: int
    authorization_id: str
    production_scope_sha256: str
    suite_id: str
    suite_version: str
    suite_content_sha256: str
    coding_agent_ids: tuple[str, ...]
    runtime_profiles: tuple[LearningClosedLoopRuntimeProfile, ...]
    methods: tuple[str, ...]
    scenario_ids: tuple[str, ...]
    run_count: int
    position_count: int
    agent_image_sha256: str
    evaluator_catalog_sha256: str
    evaluator_image_sha256s: tuple[str, ...]
    allow_fresh_runtime_probes: bool = True
    allow_manifest_regeneration: bool = True
    allow_production_dispatch: bool = True
    allow_typed_stop_repair: bool = True
    allow_existing_source_credential_recovery: bool = True
    allow_interactive_credential_enrollment: bool = False
    allow_h2: bool = False
    allow_image_mutation: bool = False
    allow_push: bool = False
    formal_score_allowed: bool = False

    def __post_init__(self) -> None:
        if self.schema_version != LEARNING_CLOSED_LOOP_AUTHORIZATION_SCHEMA_VERSION:
            raise ValueError("unsupported learning closed-loop authorization schema")
        for name in ("authorization_id", "suite_id", "suite_version"):
            validate_stable_identifier(name, getattr(self, name))
        for name in (
            "production_scope_sha256",
            "suite_content_sha256",
            "agent_image_sha256",
            "evaluator_catalog_sha256",
        ):
            require_lowercase_sha256(name, getattr(self, name))
        for name, values in (
            ("coding_agent_ids", self.coding_agent_ids),
            ("methods", self.methods),
            ("scenario_ids", self.scenario_ids),
        ):
            if type(values) is not tuple or not values or values != tuple(sorted(set(values))):
                raise ValueError(f"{name} must be a non-empty sorted unique tuple")
            for value in values:
                validate_stable_identifier(name, value)
        if type(self.runtime_profiles) is not tuple or any(
            type(profile) is not LearningClosedLoopRuntimeProfile
            for profile in self.runtime_profiles
        ):
            raise ValueError(
                "runtime_profiles must contain LearningClosedLoopRuntimeProfile values"
            )
        expected_runtime_keys = tuple(
            (coding_agent_id, phase)
            for coding_agent_id in self.coding_agent_ids
            for phase in LearningWorkPhase
        )
        if tuple(
            (profile.coding_agent_id, profile.phase)
            for profile in self.runtime_profiles
        ) != expected_runtime_keys:
            raise ValueError(
                "runtime_profiles must exactly cover each CodingAgent diagnostic then capture"
            )
        provider_ids = tuple(
            next(
                profile.provider_id
                for profile in self.runtime_profiles
                if profile.coding_agent_id == coding_agent_id
            )
            for coding_agent_id in self.coding_agent_ids
        )
        if len(set(provider_ids)) != len(self.coding_agent_ids) or any(
            len(
                {
                    profile.provider_id
                    for profile in self.runtime_profiles
                    if profile.coding_agent_id == coding_agent_id
                }
            )
            != 1
            for coding_agent_id in self.coding_agent_ids
        ):
            raise ValueError("runtime_profiles require distinct stable provider lanes")
        if type(self.run_count) is not int or self.run_count <= 0:
            raise ValueError("run_count must be a positive integer")
        if type(self.position_count) is not int or self.position_count <= 0:
            raise ValueError("position_count must be a positive integer")
        if (
            type(self.evaluator_image_sha256s) is not tuple
            or len(self.evaluator_image_sha256s) != 12
            or self.evaluator_image_sha256s
            != tuple(sorted(set(self.evaluator_image_sha256s)))
        ):
            raise ValueError("authorization requires 12 sorted frozen evaluator images")
        for digest in self.evaluator_image_sha256s:
            require_lowercase_sha256("evaluator_image_sha256", digest)
        required_true = (
            self.allow_fresh_runtime_probes,
            self.allow_manifest_regeneration,
            self.allow_production_dispatch,
            self.allow_typed_stop_repair,
            self.allow_existing_source_credential_recovery,
        )
        required_false = (
            self.allow_interactive_credential_enrollment,
            self.allow_h2,
            self.allow_image_mutation,
            self.allow_push,
            self.formal_score_allowed,
        )
        if any(type(value) is not bool for value in required_true + required_false):
            raise ValueError("authorization capability fields must be booleans")
        if not all(required_true) or any(required_false):
            raise ValueError("learning closed-loop capability boundary is invalid")


def _protocol_scope_sha256(manifest: LearningProductionManifest) -> str:
    """Hash protocol semantics while allowing only live evidence seals to rotate."""

    protocol = json.loads(encode_learning_protocol_manifest(manifest.protocol_manifest))
    for binding in protocol["runtime_bindings"]:
        for profile in binding["profiles"]:
            del profile["live_evidence_sha256"]
    encoded = json.dumps(
        protocol,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _method_ids(manifest: LearningProductionManifest) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                f"{run.variant_id}--{run.mechanism_id}"
                for run in manifest.protocol_manifest.runs
            }
        )
    )


def _agent_image_sha256(manifest: LearningProductionManifest) -> str:
    images = {
        commitment.evidence.agent_image_sha256
        for commitment in manifest.fresh_runtime_evidence
    }
    if len(images) != 1:
        raise ValueError("closed-loop scope requires one frozen Agent image")
    return next(iter(images))


def _model_parameter_scalar(value: object) -> tuple[str, object]:
    if type(value) is str:
        return "string", value
    if type(value) is bool:
        return "boolean", value
    if type(value) is int:
        return "integer", str(value)
    if type(value) is float:
        return "float", value.hex()
    raise ValueError("model request parameter has an unsupported scalar type")


def _model_request_parameters_sha256(
    parameters: tuple[ModelRequestParameter, ...],
) -> str:
    if type(parameters) is not tuple or not parameters or any(
        type(parameter) is not ModelRequestParameter for parameter in parameters
    ):
        raise ValueError("model request parameters must be a non-empty exact tuple")
    payload = []
    for parameter in parameters:
        value_type, value = _model_parameter_scalar(parameter.value)
        payload.append(
            {
                "name": parameter.name,
                "value": value,
                "value_type": value_type,
            }
        )
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _runtime_profiles_from_manifest(
    manifest: LearningProductionManifest,
) -> tuple[LearningClosedLoopRuntimeProfile, ...]:
    evidence_by_key = {
        (commitment.evidence.coding_agent_id, commitment.evidence.phase): (
            commitment.evidence
        )
        for commitment in manifest.fresh_runtime_evidence
    }
    expected_keys = tuple(
        (coding_agent_id, phase)
        for coding_agent_id in manifest.protocol_manifest.coding_agent_ids
        for phase in LearningWorkPhase
    )
    if tuple(evidence_by_key) != expected_keys:
        raise ValueError(
            "closed-loop runtime evidence must use canonical agent/phase order"
        )
    return tuple(
        LearningClosedLoopRuntimeProfile(
            coding_agent_id=evidence_by_key[key].coding_agent_id,
            provider_id=evidence_by_key[key].provider_id,
            phase=evidence_by_key[key].phase,
            requested_model_id=evidence_by_key[key].requested_model_id,
            resolved_model_id=evidence_by_key[key].resolved_model_id,
            model_request_parameters_sha256=_model_request_parameters_sha256(
                evidence_by_key[key].model_request_parameters
            ),
        )
        for key in expected_keys
    )


def build_learning_closed_loop_authorization(
    manifest: LearningProductionManifest,
    *,
    authorization_id: str,
) -> LearningClosedLoopAuthorization:
    if type(manifest) is not LearningProductionManifest:
        raise TypeError("manifest must be a LearningProductionManifest")
    protocol = manifest.protocol_manifest
    return LearningClosedLoopAuthorization(
        schema_version=LEARNING_CLOSED_LOOP_AUTHORIZATION_SCHEMA_VERSION,
        authorization_id=authorization_id,
        production_scope_sha256=_protocol_scope_sha256(manifest),
        suite_id=protocol.suite_id,
        suite_version=protocol.suite_version,
        suite_content_sha256=protocol.suite_content_sha256,
        coding_agent_ids=protocol.coding_agent_ids,
        runtime_profiles=_runtime_profiles_from_manifest(manifest),
        methods=_method_ids(manifest),
        scenario_ids=tuple(sorted({run.scenario_id for run in protocol.runs})),
        run_count=len(protocol.runs),
        position_count=sum(len(run.positions) for run in protocol.runs),
        agent_image_sha256=_agent_image_sha256(manifest),
        evaluator_catalog_sha256=manifest.evaluator_adapter.evaluator_catalog_sha256,
        evaluator_image_sha256s=manifest.evaluator_adapter.evaluator_image_sha256s,
    )


def _authorization_payload(
    authorization: LearningClosedLoopAuthorization,
) -> dict[str, object]:
    return {
        "schema_version": authorization.schema_version,
        "authorization_id": authorization.authorization_id,
        "production_scope_sha256": authorization.production_scope_sha256,
        "suite": {
            "suite_id": authorization.suite_id,
            "suite_version": authorization.suite_version,
            "suite_content_sha256": authorization.suite_content_sha256,
        },
        "coding_agent_ids": list(authorization.coding_agent_ids),
        "runtime_profiles": [
            {
                "coding_agent_id": profile.coding_agent_id,
                "provider_id": profile.provider_id,
                "phase": profile.phase.value,
                "requested_model_id": profile.requested_model_id,
                "resolved_model_id": profile.resolved_model_id,
                "model_request_parameters_sha256": (
                    profile.model_request_parameters_sha256
                ),
            }
            for profile in authorization.runtime_profiles
        ],
        "methods": list(authorization.methods),
        "scenario_ids": list(authorization.scenario_ids),
        "run_count": authorization.run_count,
        "position_count": authorization.position_count,
        "agent_image_sha256": authorization.agent_image_sha256,
        "evaluator_catalog_sha256": authorization.evaluator_catalog_sha256,
        "evaluator_image_sha256s": list(authorization.evaluator_image_sha256s),
        "capabilities": {
            "allow_fresh_runtime_probes": authorization.allow_fresh_runtime_probes,
            "allow_manifest_regeneration": authorization.allow_manifest_regeneration,
            "allow_production_dispatch": authorization.allow_production_dispatch,
            "allow_typed_stop_repair": authorization.allow_typed_stop_repair,
            "allow_existing_source_credential_recovery": (
                authorization.allow_existing_source_credential_recovery
            ),
            "allow_interactive_credential_enrollment": (
                authorization.allow_interactive_credential_enrollment
            ),
            "allow_h2": authorization.allow_h2,
            "allow_image_mutation": authorization.allow_image_mutation,
            "allow_push": authorization.allow_push,
            "formal_score_allowed": authorization.formal_score_allowed,
        },
    }


def encode_learning_closed_loop_authorization(
    authorization: LearningClosedLoopAuthorization,
) -> bytes:
    if type(authorization) is not LearningClosedLoopAuthorization:
        raise TypeError("authorization must be a LearningClosedLoopAuthorization")
    return (
        json.dumps(
            _authorization_payload(authorization),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _exact_fields(value: dict[str, object], expected: set[str], name: str) -> None:
    if set(value) != expected:
        raise ValueError(f"{name} fields are invalid")


def _mapping(value: object, name: str) -> dict[str, object]:
    if type(value) is not dict:
        raise ValueError(f"{name} must be an object")
    return value


def _string(value: object, name: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{name} must be a string")
    return value


def _string_tuple(value: object, name: str) -> tuple[str, ...]:
    if type(value) is not list or any(type(item) is not str for item in value):
        raise ValueError(f"{name} must be a string array")
    return tuple(value)


def _decode_runtime_profiles(
    value: object,
) -> tuple[LearningClosedLoopRuntimeProfile, ...]:
    if type(value) is not list:
        raise ValueError("runtime_profiles must be an array")
    profiles = []
    expected_fields = {
        "coding_agent_id",
        "provider_id",
        "phase",
        "requested_model_id",
        "resolved_model_id",
        "model_request_parameters_sha256",
    }
    for item in value:
        raw = _mapping(item, "runtime_profile")
        _exact_fields(raw, expected_fields, "runtime_profile")
        try:
            profiles.append(
                LearningClosedLoopRuntimeProfile(
                    coding_agent_id=_string(
                        raw["coding_agent_id"],
                        "runtime_profile.coding_agent_id",
                    ),
                    provider_id=_string(
                        raw["provider_id"],
                        "runtime_profile.provider_id",
                    ),
                    phase=LearningWorkPhase(
                        _string(raw["phase"], "runtime_profile.phase")
                    ),
                    requested_model_id=_string(
                        raw["requested_model_id"],
                        "runtime_profile.requested_model_id",
                    ),
                    resolved_model_id=_string(
                        raw["resolved_model_id"],
                        "runtime_profile.resolved_model_id",
                    ),
                    model_request_parameters_sha256=_string(
                        raw["model_request_parameters_sha256"],
                        "runtime_profile.model_request_parameters_sha256",
                    ),
                )
            )
        except ValueError as error:
            raise ValueError("runtime_profile semantics are invalid") from error
    return tuple(profiles)


def _integer(value: object, name: str) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    return value


def _boolean(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean")
    return value


def decode_learning_closed_loop_authorization(
    encoded: bytes,
) -> LearningClosedLoopAuthorization:
    if type(encoded) is not bytes or not encoded or len(encoded) > _MAX_AUTHORIZATION_BYTES:
        raise ValueError("learning closed-loop authorization bytes are invalid")
    try:
        raw = json.loads(encoded.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("learning closed-loop authorization JSON is invalid") from error
    root = _mapping(raw, "authorization")
    _exact_fields(
        root,
        {
            "schema_version",
            "authorization_id",
            "production_scope_sha256",
            "suite",
            "coding_agent_ids",
            "runtime_profiles",
            "methods",
            "scenario_ids",
            "run_count",
            "position_count",
            "agent_image_sha256",
            "evaluator_catalog_sha256",
            "evaluator_image_sha256s",
            "capabilities",
        },
        "authorization",
    )
    suite = _mapping(root["suite"], "suite")
    _exact_fields(suite, {"suite_id", "suite_version", "suite_content_sha256"}, "suite")
    capabilities = _mapping(root["capabilities"], "capabilities")
    capability_names = {
        "allow_fresh_runtime_probes",
        "allow_manifest_regeneration",
        "allow_production_dispatch",
        "allow_typed_stop_repair",
        "allow_existing_source_credential_recovery",
        "allow_interactive_credential_enrollment",
        "allow_h2",
        "allow_image_mutation",
        "allow_push",
        "formal_score_allowed",
    }
    _exact_fields(capabilities, capability_names, "capabilities")
    authorization = LearningClosedLoopAuthorization(
        schema_version=_integer(root["schema_version"], "schema_version"),
        authorization_id=_string(root["authorization_id"], "authorization_id"),
        production_scope_sha256=_string(
            root["production_scope_sha256"], "production_scope_sha256"
        ),
        suite_id=_string(suite["suite_id"], "suite_id"),
        suite_version=_string(suite["suite_version"], "suite_version"),
        suite_content_sha256=_string(
            suite["suite_content_sha256"], "suite_content_sha256"
        ),
        coding_agent_ids=_string_tuple(root["coding_agent_ids"], "coding_agent_ids"),
        runtime_profiles=_decode_runtime_profiles(root["runtime_profiles"]),
        methods=_string_tuple(root["methods"], "methods"),
        scenario_ids=_string_tuple(root["scenario_ids"], "scenario_ids"),
        run_count=_integer(root["run_count"], "run_count"),
        position_count=_integer(root["position_count"], "position_count"),
        agent_image_sha256=_string(root["agent_image_sha256"], "agent_image_sha256"),
        evaluator_catalog_sha256=_string(
            root["evaluator_catalog_sha256"], "evaluator_catalog_sha256"
        ),
        evaluator_image_sha256s=_string_tuple(
            root["evaluator_image_sha256s"], "evaluator_image_sha256s"
        ),
        **{
            name: _boolean(capabilities[name], name)
            for name in sorted(capability_names)
        },
    )
    if encode_learning_closed_loop_authorization(authorization) != encoded:
        raise ValueError("learning closed-loop authorization bytes must be canonical")
    return authorization


def authorize_learning_production_manifest(
    *,
    authorization_bytes: bytes,
    authorized_authorization_sha256: str,
    production_manifest_bytes: bytes,
    now_utc: datetime,
) -> str:
    """Return the exact inner manifest SHA only when the standing scope matches."""

    authorization = require_learning_closed_loop_authorization(
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorized_authorization_sha256,
    )
    manifest = require_current_learning_production_admission(
        decode_learning_production_manifest(production_manifest_bytes),
        now_utc=now_utc,
    )
    observed = build_learning_closed_loop_authorization(
        manifest,
        authorization_id=authorization.authorization_id,
    )
    if observed != authorization:
        raise ValueError("closed-loop production scope drifted")
    return hashlib.sha256(production_manifest_bytes).hexdigest()


def require_learning_closed_loop_authorization(
    *,
    authorization_bytes: bytes,
    authorized_authorization_sha256: str,
) -> LearningClosedLoopAuthorization:
    """Verify the outer grant before any provider-backed operation may start."""

    if type(authorization_bytes) is not bytes:
        raise TypeError("authorization_bytes must be exact bytes")
    observed_authorization_sha256 = hashlib.sha256(authorization_bytes).hexdigest()
    if type(authorized_authorization_sha256) is not str or not hmac.compare_digest(
        observed_authorization_sha256,
        authorized_authorization_sha256,
    ):
        raise ValueError("exact closed-loop authorization is absent")
    return decode_learning_closed_loop_authorization(authorization_bytes)


def require_learning_closed_loop_runtime_scope(
    authorization: LearningClosedLoopAuthorization,
    *,
    observed_profiles: tuple[LearningClosedLoopRuntimeProfile, ...],
) -> LearningClosedLoopAuthorization:
    """Reject provider/model drift before any provider-backed probe starts."""

    if type(authorization) is not LearningClosedLoopAuthorization:
        raise TypeError("authorization must be a LearningClosedLoopAuthorization")
    if type(observed_profiles) is not tuple or any(
        type(profile) is not LearningClosedLoopRuntimeProfile
        for profile in observed_profiles
    ):
        raise TypeError(
            "observed_profiles must contain LearningClosedLoopRuntimeProfile values"
        )
    if observed_profiles != authorization.runtime_profiles:
        raise ValueError(
            "closed-loop provider/model runtime scope drifted before provider work"
        )
    return authorization


def require_learning_closed_loop_static_scope(
    authorization: LearningClosedLoopAuthorization,
    *,
    suite_bytes: bytes,
    expanded_suite: object,
    runtime: object,
) -> LearningClosedLoopAuthorization:
    """Reject suite/runtime drift before any fresh provider probe may start."""

    from agent_memory_lab.cli.build_application import (
        ExecutionEvaluatorCatalogBinding,
        FormalRuntimeBindings,
    )
    from agent_memory_lab.experiment_orchestrator.learning_production_planner import (
        CANONICAL_LEARNING_PRODUCTION_AGENT_LANES,
        CANONICAL_LEARNING_PRODUCTION_METHODS,
    )
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
        build_learning_gateway_profile_set,
    )
    from agent_memory_lab.models.benchmark import (
        ExpandedBenchmarkSuite,
        LearningBenchmarkSuite,
    )

    if type(authorization) is not LearningClosedLoopAuthorization:
        raise TypeError("authorization must be a LearningClosedLoopAuthorization")
    if type(suite_bytes) is not bytes:
        raise TypeError("suite_bytes must be exact bytes")
    if (
        type(expanded_suite) is not ExpandedBenchmarkSuite
        or type(expanded_suite.suite) is not LearningBenchmarkSuite
        or expanded_suite.is_subset
    ):
        raise ValueError("closed-loop preflight requires the full learning suite")
    if type(runtime) is not FormalRuntimeBindings:
        raise ValueError("closed-loop preflight requires exact runtime bindings")
    suite = expanded_suite.suite
    if (
        suite.suite_id != authorization.suite_id
        or suite.version != authorization.suite_version
        or hashlib.sha256(suite_bytes).hexdigest()
        != authorization.suite_content_sha256
    ):
        raise ValueError("closed-loop suite scope drifted before provider work")
    scenario_ids = tuple(
        sorted(scenario.scenario_id for scenario in expanded_suite.repository_scenarios)
    )
    if scenario_ids != authorization.scenario_ids:
        raise ValueError("closed-loop scenario scope drifted before provider work")
    methods = tuple(
        sorted(
            f"{method.variant_id}--{method.mechanism_id}"
            for method in CANONICAL_LEARNING_PRODUCTION_METHODS
        )
    )
    if methods != authorization.methods:
        raise ValueError("closed-loop method scope drifted before provider work")
    agents = tuple(
        sorted(lane.coding_agent_id for lane in CANONICAL_LEARNING_PRODUCTION_AGENT_LANES)
    )
    if agents != authorization.coding_agent_ids:
        raise ValueError("closed-loop CodingAgent scope drifted before provider work")
    task_count = sum(
        len(scenario.coding_tasks) for scenario in expanded_suite.repository_scenarios
    )
    expected_run_count = len(agents) * len(methods) * len(scenario_ids)
    expected_position_count = task_count * len(agents) * len(methods)
    if (
        expected_run_count != authorization.run_count
        or expected_position_count != authorization.position_count
    ):
        raise ValueError("closed-loop run/position scope drifted before provider work")
    runtime_agents = tuple(sorted(agent.coding_agent_id for agent in runtime.agents))
    if runtime_agents != agents:
        raise ValueError("closed-loop provider lane scope drifted before provider work")
    construction = runtime.execution_environment_runtime.construction_spec
    runtime_agent_by_id = {
        agent.coding_agent_id: agent for agent in runtime.agents
    }
    gateway_profiles = build_learning_gateway_profile_set(construction)
    gateway_profiles_by_agent = {
        profiles.diagnostic.coding_agent_id: profiles
        for profiles in gateway_profiles
    }
    observed_runtime_profiles = tuple(
        LearningClosedLoopRuntimeProfile(
            coding_agent_id=coding_agent_id,
            provider_id=runtime_agent_by_id[coding_agent_id].provider_id,
            phase=phase,
            requested_model_id=(
                gateway_profiles_by_agent[coding_agent_id]
                .for_phase(phase)
                .model_runtime.requested_model_id
            ),
            resolved_model_id=(
                gateway_profiles_by_agent[coding_agent_id]
                .for_phase(phase)
                .model_runtime.resolved_model_id
            ),
            model_request_parameters_sha256=_model_request_parameters_sha256(
                gateway_profiles_by_agent[coding_agent_id]
                .for_phase(phase)
                .model_runtime.model_request_parameters
            ),
        )
        for coding_agent_id in agents
        for phase in LearningWorkPhase
    )
    require_learning_closed_loop_runtime_scope(
        authorization,
        observed_profiles=observed_runtime_profiles,
    )
    image_agents = tuple(binding.coding_agent_id for binding in construction.agent_images)
    image_sha256s = {
        binding.image.image_content_id.removeprefix("sha256:")
        for binding in construction.agent_images
    }
    if image_agents != agents or image_sha256s != {authorization.agent_image_sha256}:
        raise ValueError("closed-loop frozen Agent image drifted before provider work")
    evaluator = construction.evaluator
    if type(evaluator) is not ExecutionEvaluatorCatalogBinding:
        raise ValueError("closed-loop evaluator catalog is unavailable before provider work")
    evaluator_images = tuple(
        sorted(
            {
                route.image.image_content_id.removeprefix("sha256:")
                for route in evaluator.catalog.routes
            }
        )
    )
    if (
        evaluator.catalog.content_sha256 != authorization.evaluator_catalog_sha256
        or evaluator_images != authorization.evaluator_image_sha256s
    ):
        raise ValueError("closed-loop frozen evaluator scope drifted before provider work")
    runtime_mechanisms = {item.mechanism_id for item in runtime.memory_mechanisms}
    expected_mechanisms = {
        method.mechanism_id for method in CANONICAL_LEARNING_PRODUCTION_METHODS
    }
    if runtime_mechanisms != expected_mechanisms:
        raise ValueError("closed-loop memory method runtime drifted before provider work")
    return authorization
