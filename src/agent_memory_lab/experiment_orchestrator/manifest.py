"""Strict JSON contract for resolved plans and exact formal runtime authorization."""

from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
from typing import Any

from agent_memory_lab.execution.tool_mediator import (
    authoritative_tool_descriptor_json,
    decode_authoritative_tool_descriptor,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import PlannedExperiment
from agent_memory_lab.models.agent_setup import (
    HookHandlerExecutionPolicy,
    ResolvedAgentHook,
)
from agent_memory_lab.models.benchmark import CodeStatePolicy
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from agent_memory_lab.models.experiment import (
    CodingAgentRuntimeDeclaration,
    ComparisonBlock,
    EvaluatorCatalogRouteRuntimeDeclaration,
    EvaluatorCatalogRuntimeDeclaration,
    EvaluatorRuntimeDeclaration,
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    ExperimentManifest,
    ExperimentPlan,
    ExperimentSchedule,
    ExperimentVariant,
    FormalExecutionDispatchPolicy,
    FormalExecutionLane,
    FormalExecutionLaneProtocol,
    FormalHookDispatchDeclaration,
    FormalRuntimeDeclaration,
    FormalToolMediatorDeclaration,
    MechanismRuntimeDeclaration,
    ModelRequestParameter,
    RuntimeCliVersionPin,
    RuntimeContainerImageDeclaration,
    RuntimeContractPin,
    RuntimeDependencyVersionPin,
    RuntimeToolPin,
    ScenarioContentPin,
    ScheduledBenchmarkRun,
    SchedulingPolicy,
    VariantRole,
    VariantRuntimeDeclaration,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.hook_dispatch import (
    HookCadenceEffectEvidence,
    HookDispatchDeduplicationPolicy,
    HookDispatchPolicy,
    HookEffectPolicy,
    HookEventIdentitySource,
)
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.scheduler.balanced import build_experiment_schedule
from agent_memory_lab.scheduler.formal_lanes import (
    build_formal_execution_lane_protocol,
)


class ExperimentManifestWireError(ValueError):
    """The resolved experiment manifest is incomplete or internally inconsistent."""


def build_experiment_manifest(
    planned: PlannedExperiment,
    *,
    runtime_declaration: FormalRuntimeDeclaration | None = None,
) -> ExperimentManifest:
    _require_deterministic_schedule(planned.plan, planned.schedule)
    selected_ids = {
        scenario.scenario_id for scenario in planned.expanded_suite.repository_scenarios
    }
    scenario_by_id = {
        scenario.scenario_id: scenario for scenario in planned.expanded_suite.repository_scenarios
    }
    pins = tuple(
        ScenarioContentPin(
            scenario_id=reference.scenario_id,
            content_sha256=reference.content_sha256,
            coding_task_count=len(scenario_by_id[reference.scenario_id].coding_tasks),
            code_state_policy=scenario_by_id[reference.scenario_id].code_state_policy,
            coding_task_ids=tuple(
                task.coding_task_id for task in scenario_by_id[reference.scenario_id].coding_tasks
            ),
        )
        for reference in planned.expanded_suite.suite.repository_scenarios
        if reference.scenario_id in selected_ids
    )
    return ExperimentManifest(
        schema_version=(
            6
            if runtime_declaration is not None and runtime_declaration.evaluator_catalog is not None
            else 5
            if runtime_declaration is not None
            else 3
        ),
        plan=planned.plan,
        resolved_policies=planned.resolved_policies,
        schedule=planned.schedule,
        scenario_content_pins=pins,
        suite_is_subset=planned.expanded_suite.is_subset,
        estimated_max_duration_seconds=planned.estimated_max_duration_seconds,
        runtime_declaration=runtime_declaration,
        execution_lane_protocol=(
            None
            if runtime_declaration is None
            else build_formal_execution_lane_protocol(
                planned.schedule,
                runtime_declaration,
            )
        ),
    )


def write_experiment_manifest(
    manifest: ExperimentManifest,
    destination: Path,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    encoded = encode_experiment_manifest(manifest)
    with destination.open("xb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())


def encode_experiment_manifest(manifest: ExperimentManifest) -> bytes:
    """Return the sole canonical byte representation accepted for live authorization."""

    if type(manifest) is not ExperimentManifest:
        raise TypeError("manifest must be an ExperimentManifest")
    return (
        json.dumps(
            _manifest_json(manifest),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    ).encode("utf-8")


def load_experiment_manifest(path: Path) -> ExperimentManifest:
    return decode_experiment_manifest(path.read_bytes())


def decode_experiment_manifest(encoded: bytes) -> ExperimentManifest:
    try:
        raw = _mapping(
            json.loads(
                encoded.decode("utf-8"),
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_non_finite_json_number,
            ),
            "manifest",
        )
        schema_version = raw.get("schema_version")
        if schema_version not in (3, 4, 5, 6):
            raise ExperimentManifestWireError("schema_version must be one of 3, 4, 5, or 6")
        manifest_fields = {
            "schema_version",
            "plan",
            "policy_resolution",
            "scenario_content_pins",
            "suite_is_subset",
            "schedule",
            "estimated_max_duration_seconds",
            "runtime",
        }
        if schema_version in (5, 6):
            manifest_fields.add("execution_lane_protocol")
        _require_exact_fields(
            raw,
            manifest_fields,
            "manifest",
        )
        plan = _decode_plan(raw.get("plan"))
        policies = _decode_resolved_policies(raw.get("policy_resolution"))
        schedule = _decode_schedule(raw.get("schedule"))
        _require_deterministic_schedule(plan, schedule)
        pins = tuple(
            ScenarioContentPin(
                scenario_id=_string(
                    _mapping(item, "scenario pin").get("scenario_id"),
                    "scenario_id",
                ),
                content_sha256=_sha256(
                    _mapping(item, "scenario pin").get("content_sha256"),
                    "content_sha256",
                ),
                coding_task_count=_positive_integer(
                    _mapping(item, "scenario pin").get("coding_task_count"),
                    "coding_task_count",
                ),
                code_state_policy=_enum(
                    CodeStatePolicy,
                    _mapping(item, "scenario pin").get("code_state_policy"),
                    "code_state_policy",
                ),
                coding_task_ids=tuple(
                    _string(task_id, "coding_task_id")
                    for task_id in _list(
                        _mapping(item, "scenario pin").get("coding_task_ids"),
                        "coding_task_ids",
                    )
                ),
            )
            for item in _decode_scenario_pins(raw.get("scenario_content_pins"))
        )
        return ExperimentManifest(
            schema_version=schema_version,
            plan=plan,
            resolved_policies=policies,
            schedule=schedule,
            scenario_content_pins=pins,
            suite_is_subset=_boolean(raw.get("suite_is_subset"), "suite_is_subset"),
            estimated_max_duration_seconds=_positive_integer(
                raw.get("estimated_max_duration_seconds"),
                "estimated_max_duration_seconds",
            ),
            runtime_declaration=_decode_optional_runtime(
                raw.get("runtime"),
                schema_version=schema_version,
            ),
            execution_lane_protocol=(
                None
                if schema_version in (3, 4)
                else _decode_execution_lane_protocol(raw.get("execution_lane_protocol"))
            ),
        )
    except ExperimentManifestWireError:
        raise
    except (TypeError, ValueError) as error:
        raise ExperimentManifestWireError(str(error)) from error


def _require_deterministic_schedule(
    plan: ExperimentPlan,
    schedule: ExperimentSchedule,
) -> None:
    if schedule != build_experiment_schedule(plan):
        raise ExperimentManifestWireError(
            "schedule must exactly match the deterministic schedule compiled from plan and seed"
        )


def _manifest_json(manifest: ExperimentManifest) -> dict[str, Any]:
    plan = manifest.plan
    encoded = {
        "schema_version": manifest.schema_version,
        "plan": {
            "plan_id": plan.plan_id,
            "suite_id": plan.suite_id,
            "suite_version": plan.suite_version,
            "suite_content_sha256": plan.suite_content_sha256,
            "scenario_ids": list(plan.scenario_ids),
            "coding_agent_ids": list(plan.coding_agent_ids),
            "variants": [
                {
                    "variant_id": variant.variant_id,
                    "mechanism_id": variant.mechanism_id,
                    "role": variant.role.value,
                }
                for variant in plan.variants
            ],
            "repetitions": plan.repetitions,
            "scheduling_policy": plan.scheduling_policy.value,
            "randomization_seed": plan.randomization_seed,
            "attempt_policy_override": _optional_attempt_policy_json(plan.attempt_policy_override),
            "phase_deadline_policy_override": _optional_phase_policy_json(
                plan.phase_deadline_policy_override
            ),
            "max_replacement_blocks": plan.max_replacement_blocks,
        },
        "policy_resolution": _resolved_policies_json(manifest.resolved_policies),
        "scenario_content_pins": [
            {
                "scenario_id": pin.scenario_id,
                "content_sha256": pin.content_sha256,
                "coding_task_count": pin.coding_task_count,
                "code_state_policy": pin.code_state_policy.value,
                "coding_task_ids": list(pin.coding_task_ids),
            }
            for pin in manifest.scenario_content_pins
        ],
        "suite_is_subset": manifest.suite_is_subset,
        "schedule": {
            "plan_id": manifest.schedule.plan_id,
            "randomization_seed": manifest.schedule.randomization_seed,
            "comparative": manifest.schedule.comparative,
            "runs": [
                {
                    "run_id": run.run_id,
                    "block_id": run.block_id,
                    "coding_agent_id": run.coding_agent_id,
                    "scenario_id": run.scenario_id,
                    "repetition": run.repetition,
                    "variant_id": run.variant_id,
                    "planned_ordinal": run.planned_ordinal,
                    "planned_block_ordinal": block.planned_block_ordinal,
                }
                for block in manifest.schedule.blocks
                for run in block.runs
            ],
        },
        "estimated_max_duration_seconds": manifest.estimated_max_duration_seconds,
        "runtime": _optional_runtime_json(manifest.runtime_declaration),
    }
    if manifest.schema_version in (5, 6):
        encoded["execution_lane_protocol"] = _execution_lane_protocol_json(
            manifest.execution_lane_protocol
        )
    return encoded


def _execution_lane_protocol_json(
    protocol: FormalExecutionLaneProtocol | None,
) -> dict[str, Any]:
    if type(protocol) is not FormalExecutionLaneProtocol:
        raise ValueError("runtime-bound manifests require an execution lane protocol")
    return {
        "dispatch_policy": protocol.dispatch_policy.value,
        "max_concurrent_benchmark_runs": protocol.max_concurrent_benchmark_runs,
        "max_concurrent_per_lane": protocol.max_concurrent_per_lane,
        "strict_serial_per_provider": protocol.strict_serial_per_provider,
        "lanes": [
            {
                "lane_id": lane.lane_id,
                "lane_ordinal": lane.lane_ordinal,
                "coding_agent_id": lane.coding_agent_id,
                "provider_id": lane.provider_id,
                "ordered_run_ids": list(lane.ordered_run_ids),
            }
            for lane in protocol.lanes
        ],
    }


def _decode_execution_lane_protocol(value: Any) -> FormalExecutionLaneProtocol:
    raw = _exact_mapping(
        value,
        "execution lane protocol",
        {
            "dispatch_policy",
            "max_concurrent_benchmark_runs",
            "max_concurrent_per_lane",
            "strict_serial_per_provider",
            "lanes",
        },
    )
    lanes = tuple(
        FormalExecutionLane(
            lane_id=_string(lane["lane_id"], "lane_id"),
            lane_ordinal=_positive_integer(lane["lane_ordinal"], "lane_ordinal"),
            coding_agent_id=_string(lane["coding_agent_id"], "lane coding_agent_id"),
            provider_id=_string(lane["provider_id"], "lane provider_id"),
            ordered_run_ids=tuple(
                _string(run_id, "lane ordered run_id")
                for run_id in _list(
                    lane["ordered_run_ids"],
                    "lane ordered_run_ids",
                )
            ),
        )
        for lane in (
            _exact_mapping(
                entry,
                "formal benchmark execution lane",
                {
                    "lane_id",
                    "lane_ordinal",
                    "coding_agent_id",
                    "provider_id",
                    "ordered_run_ids",
                },
            )
            for entry in _list(raw["lanes"], "execution lanes")
        )
    )
    return FormalExecutionLaneProtocol(
        dispatch_policy=_enum(
            FormalExecutionDispatchPolicy,
            raw["dispatch_policy"],
            "formal benchmark execution dispatch_policy",
        ),
        max_concurrent_benchmark_runs=_positive_integer(
            raw["max_concurrent_benchmark_runs"],
            "max_concurrent_benchmark_runs",
        ),
        max_concurrent_per_lane=_positive_integer(
            raw["max_concurrent_per_lane"],
            "max_concurrent_per_lane",
        ),
        strict_serial_per_provider=_boolean(
            raw["strict_serial_per_provider"],
            "strict_serial_per_provider",
        ),
        lanes=lanes,
    )


def _optional_runtime_json(
    runtime: FormalRuntimeDeclaration | None,
) -> dict[str, Any] | None:
    if runtime is None:
        return None
    encoded = {
        "coding_agents": [
            {
                "coding_agent_id": agent.coding_agent_id,
                "provider_id": agent.provider_id,
                "model_id": agent.model_id,
                "model_request_parameters": [
                    {"name": parameter.name, "value": parameter.value}
                    for parameter in agent.model_request_parameters
                ],
                "image": _runtime_image_json(agent.image),
            }
            for agent in runtime.coding_agents
        ],
        "evaluator": (
            None
            if runtime.evaluator is None
            else {
                "evaluator_id": runtime.evaluator.evaluator_id,
                "configuration_sha256": runtime.evaluator.configuration_sha256,
                "image": _runtime_image_json(runtime.evaluator.image),
            }
        ),
        "execution_environment": _execution_environment_runtime_json(runtime.execution_environment),
        "mechanisms": [
            {
                "mechanism_id": mechanism.mechanism_id,
                "configuration_sha256": mechanism.configuration_sha256,
            }
            for mechanism in runtime.mechanisms
        ],
        "variants": [
            {
                "variant_id": variant.variant_id,
                "mechanism_id": variant.mechanism_id,
                "configuration_sha256": variant.configuration_sha256,
            }
            for variant in runtime.variants
        ],
        "hook_dispatches": [
            {
                "coding_agent_id": declaration.coding_agent_id,
                "coding_task_id": declaration.coding_task_id,
                "contribution_id": declaration.contribution_id,
                "mechanism_id": declaration.mechanism_id,
                "resolved_hook": _resolved_hook_json(declaration.resolved_hook),
                "run_id": declaration.run_id,
            }
            for declaration in runtime.hook_dispatches
        ],
        "tool_mediators": [
            {
                "coding_agent_id": mediator.coding_agent_id,
                "coding_task_id": mediator.coding_task_id,
                "descriptor": authoritative_tool_descriptor_json(mediator.descriptor),
                "mechanism_id": mediator.mechanism_id,
                "run_id": mediator.run_id,
            }
            for mediator in runtime.tool_mediators
        ],
    }
    if runtime.evaluator_catalog is not None:
        encoded["evaluator_catalog"] = _evaluator_catalog_json(runtime.evaluator_catalog)
    return encoded


def _evaluator_catalog_json(
    catalog: EvaluatorCatalogRuntimeDeclaration,
) -> dict[str, Any]:
    return {
        "catalog_id": catalog.catalog_id,
        "content_sha256": catalog.content_sha256,
        "evaluator_id": catalog.evaluator_id,
        "configuration_sha256": catalog.configuration_sha256,
        "routes": [
            {
                "binding_id": route.binding_id,
                "scenario_id": route.scenario_id,
                "repository_revisions": list(route.repository_revisions),
                "image": _runtime_image_json(route.image),
                "resources": {
                    "memory": route.resources.memory,
                    "tmpfs_size": route.resources.tmpfs_size,
                    "pids_limit": route.resources.pids_limit,
                },
            }
            for route in catalog.routes
        ],
    }


def _resolved_hook_json(hook: ResolvedAgentHook) -> dict[str, Any]:
    return {
        "dispatch_policy": _hook_dispatch_policy_json(hook.dispatch_policy),
        "handler_content_sha256": hook.handler_content_sha256,
        "handler_execution_policy": hook.handler_execution_policy.value,
        "handler_path": str(hook.handler_path),
        "hook_id": hook.hook_id,
        "native_event": hook.native_event,
        "native_matcher": hook.native_matcher,
        "relay_command": list(hook.relay_command),
        "timeout_seconds": hook.timeout_seconds,
    }


def _hook_dispatch_policy_json(policy: HookDispatchPolicy) -> dict[str, Any]:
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
        "identity_source": policy.identity_source.value,
        "native_hook_contract_version": policy.native_hook_contract_version,
        "provider_exactly_once_claimed": policy.provider_exactly_once_claimed,
        "provider_id": policy.provider_id,
    }


def _execution_environment_runtime_json(
    runtime: ExecutionEnvironmentRuntimeDeclaration,
) -> dict[str, Any]:
    return {
        "implementation_id": runtime.implementation_id,
        "implementation_version": runtime.implementation_version,
        "configuration_sha256": runtime.configuration_sha256,
        "agent_network_mode": runtime.agent_network_mode.value,
        "evaluator_network_mode": runtime.evaluator_network_mode.value,
        "model_gateway_contracts": [
            _runtime_contract_pin_json(contract) for contract in runtime.model_gateway_contracts
        ],
        "oauth_gateway_contracts": [
            _runtime_contract_pin_json(contract) for contract in runtime.oauth_gateway_contracts
        ],
        "gateway_profile_contracts": [
            _runtime_contract_pin_json(contract) for contract in runtime.gateway_profile_contracts
        ],
        "attempt_gateway_policy_contracts": [
            _runtime_contract_pin_json(contract)
            for contract in runtime.attempt_gateway_policy_contracts
        ],
        "oauth_bootstrap_gateway_policy_contracts": [
            _runtime_contract_pin_json(contract)
            for contract in runtime.oauth_bootstrap_gateway_policy_contracts
        ],
        "credential_materialization_profiles": [
            _runtime_contract_pin_json(contract)
            for contract in runtime.credential_materialization_profiles
        ],
        "project_oauth_source_profile": (
            None
            if runtime.project_oauth_source_profile is None
            else _runtime_contract_pin_json(runtime.project_oauth_source_profile)
        ),
        "mount_profile": _runtime_contract_pin_json(runtime.mount_profile),
        "hook_relay_profile": _runtime_contract_pin_json(runtime.hook_relay_profile),
        "tool_mediator_profile": _runtime_contract_pin_json(runtime.tool_mediator_profile),
        "cleanup_profile": _runtime_contract_pin_json(runtime.cleanup_profile),
    }


def _runtime_contract_pin_json(pin: RuntimeContractPin) -> dict[str, str]:
    return {
        "contract_id": pin.contract_id,
        "content_sha256": pin.content_sha256,
    }


def _runtime_image_json(image: RuntimeContainerImageDeclaration) -> dict[str, Any]:
    return {
        "reference": image.reference,
        "content_id": image.content_id,
        "platform": image.platform,
        "python_version": image.python_version,
        "node_version": image.node_version,
        "cli_versions": [
            {
                "cli_id": value.cli_id,
                "executable_path": value.executable_path,
                "version": value.version,
            }
            for value in image.cli_versions
        ],
        "dependency_versions": [
            {"name": value.name, "version": value.version} for value in image.dependency_versions
        ],
        "tools": [
            {
                "evidence_id": value.evidence_id,
                "executable": value.executable,
                "version": value.version,
                "source_revision": value.source_revision,
                "container_path": value.container_path,
                "content_sha256": value.content_sha256,
            }
            for value in image.tools
        ],
    }


def _decode_optional_runtime(
    value: Any,
    *,
    schema_version: int,
) -> FormalRuntimeDeclaration | None:
    if value is None:
        return None
    runtime_fields = {
        "coding_agents",
        "evaluator",
        "execution_environment",
        "hook_dispatches",
        "mechanisms",
        "tool_mediators",
        "variants",
    }
    if schema_version in (4, 6):
        runtime_fields.add("evaluator_catalog")
    raw = _exact_mapping(
        value,
        "runtime",
        runtime_fields,
    )
    coding_agents = tuple(
        _decode_coding_agent_runtime(item)
        for item in _list(raw["coding_agents"], "runtime coding_agents")
    )
    if schema_version in (3, 5):
        evaluator = _decode_evaluator_runtime(raw["evaluator"])
        evaluator_catalog = None
    else:
        if raw["evaluator"] is not None:
            raise ExperimentManifestWireError("catalog-bound runtime evaluator must be null")
        evaluator = None
        evaluator_catalog = _decode_evaluator_catalog(raw["evaluator_catalog"])
    mechanisms = tuple(
        MechanismRuntimeDeclaration(
            mechanism_id=_string(item["mechanism_id"], "mechanism_id"),
            configuration_sha256=_sha256(
                item["configuration_sha256"],
                "mechanism configuration_sha256",
            ),
        )
        for item in (
            _exact_mapping(
                entry,
                "runtime mechanism",
                {"mechanism_id", "configuration_sha256"},
            )
            for entry in _list(raw["mechanisms"], "runtime mechanisms")
        )
    )
    variants = tuple(
        VariantRuntimeDeclaration(
            variant_id=_string(item["variant_id"], "variant_id"),
            mechanism_id=_string(item["mechanism_id"], "mechanism_id"),
            configuration_sha256=_sha256(
                item["configuration_sha256"],
                "variant configuration_sha256",
            ),
        )
        for item in (
            _exact_mapping(
                entry,
                "runtime variant",
                {"variant_id", "mechanism_id", "configuration_sha256"},
            )
            for entry in _list(raw["variants"], "runtime variants")
        )
    )
    hook_dispatches = tuple(
        FormalHookDispatchDeclaration(
            run_id=_string(item["run_id"], "hook dispatch run_id"),
            coding_task_id=_string(
                item["coding_task_id"],
                "hook dispatch coding_task_id",
            ),
            coding_agent_id=_string(
                item["coding_agent_id"],
                "hook dispatch coding_agent_id",
            ),
            mechanism_id=_string(
                item["mechanism_id"],
                "hook dispatch mechanism_id",
            ),
            contribution_id=_string(
                item["contribution_id"],
                "hook dispatch contribution_id",
            ),
            resolved_hook=_decode_resolved_hook(item["resolved_hook"]),
        )
        for item in (
            _exact_mapping(
                entry,
                "runtime hook dispatch",
                {
                    "coding_agent_id",
                    "coding_task_id",
                    "contribution_id",
                    "mechanism_id",
                    "resolved_hook",
                    "run_id",
                },
            )
            for entry in _list(raw["hook_dispatches"], "runtime hook_dispatches")
        )
    )
    tool_mediators = tuple(
        FormalToolMediatorDeclaration(
            run_id=_string(item["run_id"], "tool mediator run_id"),
            coding_task_id=_string(
                item["coding_task_id"],
                "tool mediator coding_task_id",
            ),
            coding_agent_id=_string(
                item["coding_agent_id"],
                "tool mediator coding_agent_id",
            ),
            mechanism_id=_string(
                item["mechanism_id"],
                "tool mediator mechanism_id",
            ),
            descriptor=decode_authoritative_tool_descriptor(item["descriptor"]),
        )
        for item in (
            _exact_mapping(
                entry,
                "runtime tool mediator",
                {
                    "coding_agent_id",
                    "coding_task_id",
                    "descriptor",
                    "mechanism_id",
                    "run_id",
                },
            )
            for entry in _list(raw["tool_mediators"], "runtime tool_mediators")
        )
    )
    return FormalRuntimeDeclaration(
        coding_agents=coding_agents,
        evaluator=evaluator,
        execution_environment=_decode_execution_environment_runtime(raw["execution_environment"]),
        mechanisms=mechanisms,
        variants=variants,
        hook_dispatches=hook_dispatches,
        tool_mediators=tool_mediators,
        evaluator_catalog=evaluator_catalog,
    )


def _decode_evaluator_catalog(value: Any) -> EvaluatorCatalogRuntimeDeclaration:
    raw = _exact_mapping(
        value,
        "evaluator catalog runtime",
        {
            "catalog_id",
            "content_sha256",
            "evaluator_id",
            "configuration_sha256",
            "routes",
        },
    )
    routes = []
    for entry in _list(raw["routes"], "evaluator catalog routes"):
        route = _exact_mapping(
            entry,
            "evaluator catalog route",
            {"binding_id", "scenario_id", "repository_revisions", "image", "resources"},
        )
        resources = _exact_mapping(
            route["resources"],
            "evaluator catalog route resources",
            {"memory", "tmpfs_size", "pids_limit"},
        )
        routes.append(
            EvaluatorCatalogRouteRuntimeDeclaration(
                binding_id=_string(route["binding_id"], "evaluator catalog binding_id"),
                scenario_id=_string(route["scenario_id"], "evaluator catalog scenario_id"),
                repository_revisions=tuple(
                    _string(item, "evaluator catalog repository revision")
                    for item in _list(
                        route["repository_revisions"],
                        "evaluator catalog repository_revisions",
                    )
                ),
                image=_decode_runtime_image(route["image"]),
                resources=EvaluatorResourceProfile(
                    memory=_string(resources["memory"], "evaluator memory"),
                    tmpfs_size=_string(resources["tmpfs_size"], "evaluator tmpfs_size"),
                    pids_limit=_positive_integer(
                        resources["pids_limit"],
                        "evaluator pids_limit",
                    ),
                ),
            )
        )
    return EvaluatorCatalogRuntimeDeclaration(
        catalog_id=_string(raw["catalog_id"], "evaluator catalog_id"),
        content_sha256=_sha256(raw["content_sha256"], "evaluator catalog content_sha256"),
        evaluator_id=_string(raw["evaluator_id"], "evaluator catalog evaluator_id"),
        configuration_sha256=_sha256(
            raw["configuration_sha256"],
            "evaluator catalog configuration_sha256",
        ),
        routes=tuple(routes),
    )


def _decode_resolved_hook(value: Any) -> ResolvedAgentHook:
    raw = _exact_mapping(
        value,
        "resolved hook",
        {
            "dispatch_policy",
            "handler_content_sha256",
            "handler_execution_policy",
            "handler_path",
            "hook_id",
            "native_event",
            "native_matcher",
            "relay_command",
            "timeout_seconds",
        },
    )
    native_matcher = raw["native_matcher"]
    return ResolvedAgentHook(
        hook_id=_string(raw["hook_id"], "resolved hook hook_id"),
        native_event=_string(raw["native_event"], "resolved hook native_event"),
        native_matcher=(
            None
            if native_matcher is None
            else _string(native_matcher, "resolved hook native_matcher")
        ),
        handler_path=PurePosixPath(_string(raw["handler_path"], "resolved hook handler_path")),
        handler_content_sha256=_sha256(
            raw["handler_content_sha256"],
            "resolved hook handler_content_sha256",
        ),
        handler_execution_policy=_enum(
            HookHandlerExecutionPolicy,
            raw["handler_execution_policy"],
            "resolved hook handler_execution_policy",
        ),
        timeout_seconds=_positive_integer(
            raw["timeout_seconds"],
            "resolved hook timeout_seconds",
        ),
        dispatch_policy=_decode_hook_dispatch_policy(raw["dispatch_policy"]),
        relay_command=tuple(
            _string(token, "resolved hook relay command token")
            for token in _list(raw["relay_command"], "resolved hook relay_command")
        ),
    )


def _decode_hook_dispatch_policy(value: Any) -> HookDispatchPolicy:
    raw = _exact_mapping(
        value,
        "hook dispatch policy",
        {
            "cadence_effect_evidence",
            "deduplication_policy",
            "effect_policy",
            "identity_source",
            "native_hook_contract_version",
            "provider_exactly_once_claimed",
            "provider_id",
        },
    )
    evidence_value = raw["cadence_effect_evidence"]
    evidence = None
    if evidence_value is not None:
        evidence_raw = _exact_mapping(
            evidence_value,
            "hook cadence/effect evidence",
            {
                "content_sha256",
                "evidence_id",
                "native_hook_contract_version",
                "provider_id",
            },
        )
        evidence = HookCadenceEffectEvidence(
            evidence_id=_string(evidence_raw["evidence_id"], "hook evidence_id"),
            provider_id=_string(evidence_raw["provider_id"], "hook evidence provider_id"),
            native_hook_contract_version=_string(
                evidence_raw["native_hook_contract_version"],
                "hook evidence native_hook_contract_version",
            ),
            content_sha256=_sha256(
                evidence_raw["content_sha256"],
                "hook evidence content_sha256",
            ),
        )
    return HookDispatchPolicy(
        provider_id=_string(raw["provider_id"], "hook dispatch provider_id"),
        native_hook_contract_version=_string(
            raw["native_hook_contract_version"],
            "hook dispatch native_hook_contract_version",
        ),
        effect_policy=_enum(
            HookEffectPolicy,
            raw["effect_policy"],
            "hook dispatch effect_policy",
        ),
        identity_source=_enum(
            HookEventIdentitySource,
            raw["identity_source"],
            "hook dispatch identity_source",
        ),
        deduplication_policy=_enum(
            HookDispatchDeduplicationPolicy,
            raw["deduplication_policy"],
            "hook dispatch deduplication_policy",
        ),
        cadence_effect_evidence=evidence,
        provider_exactly_once_claimed=_boolean(
            raw["provider_exactly_once_claimed"],
            "hook dispatch provider_exactly_once_claimed",
        ),
    )


def _decode_execution_environment_runtime(
    value: Any,
) -> ExecutionEnvironmentRuntimeDeclaration:
    raw = _exact_mapping(
        value,
        "execution environment runtime",
        {
            "implementation_id",
            "implementation_version",
            "configuration_sha256",
            "agent_network_mode",
            "evaluator_network_mode",
            "model_gateway_contracts",
            "oauth_gateway_contracts",
            "gateway_profile_contracts",
            "attempt_gateway_policy_contracts",
            "oauth_bootstrap_gateway_policy_contracts",
            "credential_materialization_profiles",
            "project_oauth_source_profile",
            "mount_profile",
            "hook_relay_profile",
            "tool_mediator_profile",
            "cleanup_profile",
        },
    )
    return ExecutionEnvironmentRuntimeDeclaration(
        implementation_id=_string(raw["implementation_id"], "implementation_id"),
        implementation_version=_string(
            raw["implementation_version"],
            "implementation_version",
        ),
        configuration_sha256=_sha256(
            raw["configuration_sha256"],
            "execution environment configuration_sha256",
        ),
        agent_network_mode=_enum(
            ExecutionNetworkMode,
            raw["agent_network_mode"],
            "agent_network_mode",
        ),
        evaluator_network_mode=_enum(
            ExecutionNetworkMode,
            raw["evaluator_network_mode"],
            "evaluator_network_mode",
        ),
        model_gateway_contracts=_decode_runtime_contract_pins(
            raw["model_gateway_contracts"],
            "model_gateway_contracts",
        ),
        oauth_gateway_contracts=_decode_runtime_contract_pins(
            raw["oauth_gateway_contracts"],
            "oauth_gateway_contracts",
        ),
        gateway_profile_contracts=_decode_runtime_contract_pins(
            raw["gateway_profile_contracts"],
            "gateway_profile_contracts",
        ),
        attempt_gateway_policy_contracts=_decode_runtime_contract_pins(
            raw["attempt_gateway_policy_contracts"],
            "attempt_gateway_policy_contracts",
        ),
        oauth_bootstrap_gateway_policy_contracts=_decode_runtime_contract_pins(
            raw["oauth_bootstrap_gateway_policy_contracts"],
            "oauth_bootstrap_gateway_policy_contracts",
        ),
        credential_materialization_profiles=_decode_runtime_contract_pins(
            raw["credential_materialization_profiles"],
            "credential_materialization_profiles",
        ),
        project_oauth_source_profile=(
            None
            if raw["project_oauth_source_profile"] is None
            else _decode_runtime_contract_pin(
                raw["project_oauth_source_profile"],
                "project_oauth_source_profile",
            )
        ),
        mount_profile=_decode_runtime_contract_pin(
            raw["mount_profile"],
            "mount_profile",
        ),
        hook_relay_profile=_decode_runtime_contract_pin(
            raw["hook_relay_profile"],
            "hook_relay_profile",
        ),
        tool_mediator_profile=_decode_runtime_contract_pin(
            raw["tool_mediator_profile"],
            "tool_mediator_profile",
        ),
        cleanup_profile=_decode_runtime_contract_pin(
            raw["cleanup_profile"],
            "cleanup_profile",
        ),
    )


def _decode_runtime_contract_pins(value: Any, label: str) -> tuple[RuntimeContractPin, ...]:
    return tuple(
        _decode_runtime_contract_pin(item, f"{label} entry") for item in _list(value, label)
    )


def _decode_runtime_contract_pin(value: Any, label: str) -> RuntimeContractPin:
    raw = _exact_mapping(
        value,
        label,
        {"contract_id", "content_sha256"},
    )
    return RuntimeContractPin(
        contract_id=_string(raw["contract_id"], f"{label} contract_id"),
        content_sha256=_sha256(
            raw["content_sha256"],
            f"{label} content_sha256",
        ),
    )


def _decode_coding_agent_runtime(value: Any) -> CodingAgentRuntimeDeclaration:
    raw = _exact_mapping(
        value,
        "coding agent runtime",
        {
            "coding_agent_id",
            "provider_id",
            "model_id",
            "model_request_parameters",
            "image",
        },
    )
    parameters = tuple(
        ModelRequestParameter(
            name=_string(item["name"], "model request parameter name"),
            value=_runtime_parameter_value(item["value"]),
        )
        for item in (
            _exact_mapping(
                entry,
                "model request parameter",
                {"name", "value"},
            )
            for entry in _list(
                raw["model_request_parameters"],
                "model_request_parameters",
            )
        )
    )
    return CodingAgentRuntimeDeclaration(
        coding_agent_id=_string(raw["coding_agent_id"], "coding_agent_id"),
        provider_id=_string(raw["provider_id"], "provider_id"),
        model_id=_string(raw["model_id"], "model_id"),
        model_request_parameters=parameters,
        image=_decode_runtime_image(raw["image"]),
    )


def _decode_evaluator_runtime(value: Any) -> EvaluatorRuntimeDeclaration:
    raw = _exact_mapping(
        value,
        "evaluator runtime",
        {"evaluator_id", "configuration_sha256", "image"},
    )
    return EvaluatorRuntimeDeclaration(
        evaluator_id=_string(raw["evaluator_id"], "evaluator_id"),
        configuration_sha256=_sha256(
            raw["configuration_sha256"],
            "evaluator configuration_sha256",
        ),
        image=_decode_runtime_image(raw["image"]),
    )


def _decode_runtime_image(value: Any) -> RuntimeContainerImageDeclaration:
    raw = _exact_mapping(
        value,
        "runtime image",
        {
            "reference",
            "content_id",
            "platform",
            "python_version",
            "node_version",
            "cli_versions",
            "dependency_versions",
            "tools",
        },
    )
    cli_versions = tuple(
        RuntimeCliVersionPin(
            cli_id=_string(item["cli_id"], "cli_id"),
            executable_path=_string(item["executable_path"], "executable_path"),
            version=_string(item["version"], "CLI version"),
        )
        for item in (
            _exact_mapping(
                entry,
                "runtime CLI version",
                {"cli_id", "executable_path", "version"},
            )
            for entry in _list(raw["cli_versions"], "runtime cli_versions")
        )
    )
    dependency_versions = tuple(
        RuntimeDependencyVersionPin(
            name=_string(item["name"], "dependency name"),
            version=_string(item["version"], "dependency version"),
        )
        for item in (
            _exact_mapping(
                entry,
                "runtime dependency version",
                {"name", "version"},
            )
            for entry in _list(
                raw["dependency_versions"],
                "runtime dependency_versions",
            )
        )
    )
    tools = tuple(
        RuntimeToolPin(
            evidence_id=_string(item["evidence_id"], "tool evidence_id"),
            executable=_string(item["executable"], "tool executable"),
            version=_string(item["version"], "tool version"),
            source_revision=_string(
                item["source_revision"],
                "tool source_revision",
            ),
            container_path=_string(item["container_path"], "tool container_path"),
            content_sha256=_sha256(
                item["content_sha256"],
                "tool content_sha256",
            ),
        )
        for item in (
            _exact_mapping(
                entry,
                "runtime tool",
                {
                    "evidence_id",
                    "executable",
                    "version",
                    "source_revision",
                    "container_path",
                    "content_sha256",
                },
            )
            for entry in _list(raw["tools"], "runtime tools")
        )
    )
    return RuntimeContainerImageDeclaration(
        reference=_string(raw["reference"], "runtime image reference"),
        content_id=_string(raw["content_id"], "runtime image content_id"),
        platform=_string(raw["platform"], "runtime image platform"),
        python_version=_string(raw["python_version"], "python_version"),
        node_version=(
            None if raw["node_version"] is None else _string(raw["node_version"], "node_version")
        ),
        cli_versions=cli_versions,
        dependency_versions=dependency_versions,
        tools=tools,
    )


def _decode_plan(value: Any) -> ExperimentPlan:
    raw = _mapping(value, "plan")
    _require_exact_fields(
        raw,
        {
            "plan_id",
            "suite_id",
            "suite_version",
            "suite_content_sha256",
            "scenario_ids",
            "coding_agent_ids",
            "variants",
            "repetitions",
            "scheduling_policy",
            "randomization_seed",
            "attempt_policy_override",
            "phase_deadline_policy_override",
            "max_replacement_blocks",
        },
        "plan",
    )
    variants = tuple(
        ExperimentVariant(
            variant_id=_string(item.get("variant_id"), "variant_id"),
            mechanism_id=_string(item.get("mechanism_id"), "mechanism_id"),
            role=_enum(VariantRole, item.get("role"), "variant role"),
        )
        for item in (
            _exact_mapping(
                raw_variant,
                "variant",
                {"variant_id", "mechanism_id", "role"},
            )
            for raw_variant in _list(raw.get("variants"), "variants")
        )
    )
    suite_hash = raw.get("suite_content_sha256")
    return ExperimentPlan(
        plan_id=_string(raw.get("plan_id"), "plan_id"),
        suite_id=_string(raw.get("suite_id"), "suite_id"),
        suite_version=_string(raw.get("suite_version"), "suite_version"),
        scenario_ids=_string_tuple(raw.get("scenario_ids"), "scenario_ids"),
        coding_agent_ids=_string_tuple(
            raw.get("coding_agent_ids"),
            "coding_agent_ids",
        ),
        variants=variants,
        repetitions=_positive_integer(raw.get("repetitions"), "repetitions"),
        scheduling_policy=_enum(
            SchedulingPolicy,
            raw.get("scheduling_policy"),
            "scheduling_policy",
        ),
        randomization_seed=_non_negative_integer(
            raw.get("randomization_seed"),
            "randomization_seed",
        ),
        attempt_policy_override=_decode_optional_attempt_policy(raw.get("attempt_policy_override")),
        phase_deadline_policy_override=_decode_optional_phase_policy(
            raw.get("phase_deadline_policy_override")
        ),
        max_replacement_blocks=_non_negative_integer(
            raw.get("max_replacement_blocks"),
            "max_replacement_blocks",
        ),
        suite_content_sha256=(
            None if suite_hash is None else _sha256(suite_hash, "suite_content_sha256")
        ),
    )


def _decode_schedule(value: Any) -> ExperimentSchedule:
    raw = _mapping(value, "schedule")
    _require_exact_fields(
        raw,
        {"plan_id", "randomization_seed", "comparative", "runs"},
        "schedule",
    )
    raw_runs = tuple(
        _exact_mapping(
            item,
            "scheduled run",
            {
                "run_id",
                "block_id",
                "coding_agent_id",
                "scenario_id",
                "repetition",
                "variant_id",
                "planned_ordinal",
                "planned_block_ordinal",
            },
        )
        for item in _list(raw.get("runs"), "scheduled runs")
    )
    blocks: list[ComparisonBlock] = []
    for item in raw_runs:
        block_id = _string(item.get("block_id"), "block_id")
        if blocks and blocks[-1].block_id == block_id:
            prior = blocks.pop()
            run = _decode_scheduled_run(item)
            blocks.append(
                ComparisonBlock(
                    block_id=prior.block_id,
                    coding_agent_id=prior.coding_agent_id,
                    scenario_id=prior.scenario_id,
                    repetition=prior.repetition,
                    planned_block_ordinal=prior.planned_block_ordinal,
                    runs=(*prior.runs, run),
                )
            )
            continue
        blocks.append(
            ComparisonBlock(
                block_id=block_id,
                coding_agent_id=_string(
                    item.get("coding_agent_id"),
                    "coding_agent_id",
                ),
                scenario_id=_string(item.get("scenario_id"), "scenario_id"),
                repetition=_positive_integer(item.get("repetition"), "repetition"),
                planned_block_ordinal=_positive_integer(
                    item.get("planned_block_ordinal"),
                    "planned_block_ordinal",
                ),
                runs=(_decode_scheduled_run(item),),
            )
        )
    return ExperimentSchedule(
        plan_id=_string(raw.get("plan_id"), "schedule plan_id"),
        randomization_seed=_non_negative_integer(
            raw.get("randomization_seed"),
            "schedule randomization_seed",
        ),
        comparative=_boolean(raw.get("comparative"), "comparative"),
        blocks=tuple(blocks),
    )


def _decode_scheduled_run(raw: dict[str, Any]) -> ScheduledBenchmarkRun:
    return ScheduledBenchmarkRun(
        run_id=_string(raw.get("run_id"), "run_id"),
        block_id=_string(raw.get("block_id"), "block_id"),
        coding_agent_id=_string(raw.get("coding_agent_id"), "coding_agent_id"),
        scenario_id=_string(raw.get("scenario_id"), "scenario_id"),
        repetition=_positive_integer(raw.get("repetition"), "repetition"),
        variant_id=_string(raw.get("variant_id"), "variant_id"),
        planned_ordinal=_positive_integer(
            raw.get("planned_ordinal"),
            "planned_ordinal",
        ),
    )


def _resolved_policies_json(policies: ResolvedPolicies) -> dict[str, Any]:
    return {
        "attempt_policy": _attempt_policy_json(policies.attempt_policy),
        "phase_deadline_policy": _phase_policy_json(policies.phase_deadline_policy),
        "feedback_policy": policies.feedback_policy.value,
        "suite_attempt_policy": _attempt_policy_json(policies.suite_attempt_policy),
        "suite_phase_deadline_policy": _phase_policy_json(policies.suite_phase_deadline_policy),
        "source": policies.source.value,
        "canonical": policies.canonical,
        "comparative": policies.comparative,
    }


def _decode_resolved_policies(value: Any) -> ResolvedPolicies:
    raw = _mapping(value, "policy_resolution")
    _require_exact_fields(
        raw,
        {
            "attempt_policy",
            "phase_deadline_policy",
            "feedback_policy",
            "suite_attempt_policy",
            "suite_phase_deadline_policy",
            "source",
            "canonical",
            "comparative",
        },
        "policy_resolution",
    )
    return ResolvedPolicies(
        attempt_policy=_decode_attempt_policy(raw.get("attempt_policy")),
        phase_deadline_policy=_decode_phase_policy(raw.get("phase_deadline_policy")),
        feedback_policy=_enum(
            FeedbackPolicy,
            raw.get("feedback_policy"),
            "feedback_policy",
        ),
        suite_attempt_policy=_decode_attempt_policy(raw.get("suite_attempt_policy")),
        suite_phase_deadline_policy=_decode_phase_policy(raw.get("suite_phase_deadline_policy")),
        source=_enum(PolicySource, raw.get("source"), "policy source"),
        canonical=_boolean(raw.get("canonical"), "canonical"),
        comparative=_boolean(raw.get("comparative"), "comparative"),
    )


def _attempt_policy_json(policy: AttemptPolicy) -> dict[str, int]:
    return {
        "max_attempts_per_coding_task": policy.max_attempts_per_coding_task,
        "agent_phase_timeout_seconds": policy.agent_phase_timeout_seconds,
    }


def _optional_attempt_policy_json(
    policy: AttemptPolicy | None,
) -> dict[str, int] | None:
    return None if policy is None else _attempt_policy_json(policy)


def _decode_attempt_policy(value: Any) -> AttemptPolicy:
    raw = _mapping(value, "AttemptPolicy")
    _require_exact_fields(
        raw,
        {"max_attempts_per_coding_task", "agent_phase_timeout_seconds"},
        "AttemptPolicy",
    )
    return AttemptPolicy(
        max_attempts_per_coding_task=_positive_integer(
            raw.get("max_attempts_per_coding_task"),
            "max_attempts_per_coding_task",
        ),
        agent_phase_timeout_seconds=_positive_integer(
            raw.get("agent_phase_timeout_seconds"),
            "agent_phase_timeout_seconds",
        ),
    )


def _decode_optional_attempt_policy(value: Any) -> AttemptPolicy | None:
    return None if value is None else _decode_attempt_policy(value)


_PHASE_FIELDS = (
    "agent_phase_close_timeout_seconds",
    "memory_setup_timeout_seconds",
    "evaluation_invocation_timeout_seconds",
    "evaluation_phase_timeout_seconds",
    "evaluation_overhead_margin_seconds",
    "finalization_timeout_seconds",
    "memory_cleanup_timeout_seconds",
    "environment_close_timeout_seconds",
)


def _phase_policy_json(policy: PhaseDeadlinePolicy) -> dict[str, int]:
    return {field: getattr(policy, field) for field in _PHASE_FIELDS}


def _optional_phase_policy_json(
    policy: PhaseDeadlinePolicy | None,
) -> dict[str, int] | None:
    return None if policy is None else _phase_policy_json(policy)


def _decode_phase_policy(value: Any) -> PhaseDeadlinePolicy:
    raw = _mapping(value, "PhaseDeadlinePolicy")
    _require_exact_fields(raw, set(_PHASE_FIELDS), "PhaseDeadlinePolicy")
    return PhaseDeadlinePolicy(
        **{field: _positive_integer(raw.get(field), field) for field in _PHASE_FIELDS}
    )


def _decode_optional_phase_policy(value: Any) -> PhaseDeadlinePolicy | None:
    return None if value is None else _decode_phase_policy(value)


def _decode_scenario_pins(value: Any) -> tuple[dict[str, Any], ...]:
    return tuple(
        _exact_mapping(
            item,
            "scenario pin",
            {
                "scenario_id",
                "content_sha256",
                "coding_task_count",
                "code_state_policy",
                "coding_task_ids",
            },
        )
        for item in _list(value, "scenario_content_pins")
    )


def _runtime_parameter_value(value: Any) -> str | int | float | bool:
    if type(value) not in (str, int, float, bool):
        raise ExperimentManifestWireError("model request parameter value must be a JSON scalar")
    return value


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ExperimentManifestWireError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _reject_non_finite_json_number(value: str) -> None:
    raise ExperimentManifestWireError(f"non-finite JSON number is forbidden: {value}")


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ExperimentManifestWireError(f"{name} must be an object")
    return value


def _exact_mapping(
    value: Any,
    name: str,
    expected_fields: set[str],
) -> dict[str, Any]:
    raw = _mapping(value, name)
    _require_exact_fields(raw, expected_fields, name)
    return raw


def _require_exact_fields(
    value: dict[str, Any],
    expected_fields: set[str],
    name: str,
) -> None:
    observed_fields = set(value)
    if observed_fields != expected_fields:
        missing = sorted(expected_fields - observed_fields)
        unknown = sorted(observed_fields - expected_fields)
        details: list[str] = []
        if missing:
            details.append(f"missing={missing}")
        if unknown:
            details.append(f"unknown={unknown}")
        raise ExperimentManifestWireError(
            f"{name} fields must match exactly ({', '.join(details)})"
        )


def _list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise ExperimentManifestWireError(f"{name} must be a list")
    return value


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ExperimentManifestWireError(f"{name} must be a non-empty string")
    return value


def _sha256(value: Any, name: str) -> str:
    text = _string(value, name)
    if len(text) != 64 or any(character not in "0123456789abcdef" for character in text):
        raise ExperimentManifestWireError(f"{name} must be a lowercase SHA-256 digest")
    return text


def _string_tuple(value: Any, name: str) -> tuple[str, ...]:
    return tuple(_string(item, name) for item in _list(value, name))


def _positive_integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ExperimentManifestWireError(f"{name} must be a positive integer")
    return value


def _non_negative_integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ExperimentManifestWireError(f"{name} must be a non-negative integer")
    return value


def _boolean(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ExperimentManifestWireError(f"{name} must be a bool")
    return value


def _enum(enum_type: type[Any], value: Any, name: str) -> Any:
    try:
        return enum_type(value)
    except (TypeError, ValueError) as error:
        raise ExperimentManifestWireError(f"{name} is invalid") from error
