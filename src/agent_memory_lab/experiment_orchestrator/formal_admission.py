"""Credential-free, plan-wide admission before any formal run can reach a position."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable
from dataclasses import dataclass, field

from agent_memory_lab.execution.container_image_admission import (
    TrustedContainerImageAdmission,
)
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.execution.tool_mediator import (
    HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
    HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import PlannedExperiment
from agent_memory_lab.interfaces.agent_setup_renderer import AgentSetupRenderer
from agent_memory_lab.interfaces.coding_agent import CodingAgent
from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.memory.agent_setup_contributions import (
    require_exact_tool_bundle_artifacts,
    resolve_authoritative_tool_descriptor,
)
from agent_memory_lab.memory.filesystem_contributions import FilesystemContributionError
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import (
    AgentHookBundle,
    AgentInstructions,
    RenderedAgentHookBundle,
    ResolvedAgentHook,
    ResolvedToolArtifact,
    SkillBundle,
    ToolBundle,
)
from agent_memory_lab.models.benchmark import RepositoryScenario
from agent_memory_lab.models.experiment import (
    CodingAgentRuntimeDeclaration,
    EvaluatorCatalogRouteRuntimeDeclaration,
    EvaluatorCatalogRuntimeDeclaration,
    EvaluatorRuntimeDeclaration,
    ExecutionEnvironmentRuntimeDeclaration,
    FormalHookDispatchDeclaration,
    FormalRuntimeDeclaration,
    FormalToolMediatorDeclaration,
    MechanismRuntimeDeclaration,
    ModelRequestParameter,
    RuntimeCliVersionPin,
    RuntimeContainerImageDeclaration,
    RuntimeDependencyVersionPin,
    RuntimeToolPin,
    VariantRuntimeDeclaration,
)
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from agent_memory_lab.models.hook_dispatch import (
    HookDispatchAdmissionError,
    require_formal_hook_dispatch_admission,
)
from agent_memory_lab.models.memory import (
    MemorySetupContext,
    MemorySetupPlan,
    MemoryStateScopeView,
    MemoryStateView,
    validate_stable_identifier,
)
from agent_memory_lab.repository_scenario.hashing import calculate_scenario_content_hash
from agent_memory_lab.repository_scenario.validation import load_repository_scenario

MemoryMechanismFactory = Callable[[], MemoryMechanism]
_FORMAL_ADMISSION_TOKEN = object()


class FormalExperimentAdmissionError(ValueError):
    """The complete formal plan is not safe to hand to a run executor."""


@dataclass(frozen=True)
class FormalContainerImage:
    """Non-capability image descriptor retained outside the formal admission path."""

    reference: str
    content_id: str
    platform: str

    def __post_init__(self) -> None:
        for name in ("reference", "content_id", "platform"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")


@dataclass(frozen=True)
class FormalAgentRuntime:
    """One planned CodingAgent plus co-sourced image and tool inspection inputs."""

    coding_agent_id: str
    provider_id: str
    model_id: str
    model_request_parameters: tuple[ModelRequestParameter, ...]
    agent: CodingAgent
    image: TrustedContainerImageAdmission

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_agent_id", self.coding_agent_id)
        validate_stable_identifier("provider_id", self.provider_id)
        validate_stable_identifier("model_id", self.model_id)
        if (
            type(self.model_request_parameters) is not tuple
            or any(
                type(parameter) is not ModelRequestParameter
                for parameter in self.model_request_parameters
            )
            or tuple(parameter.name for parameter in self.model_request_parameters)
            != tuple(sorted(parameter.name for parameter in self.model_request_parameters))
        ):
            raise ValueError(
                "model_request_parameters must be a canonical tuple of ModelRequestParameter values"
            )
        if len({parameter.name for parameter in self.model_request_parameters}) != len(
            self.model_request_parameters
        ):
            raise ValueError("model_request_parameters must have unique names")
        if not isinstance(self.agent, CodingAgent):
            raise ValueError("agent must implement CodingAgent")
        if type(self.image) is not TrustedContainerImageAdmission:
            raise ValueError("image must be a TrustedContainerImageAdmission")

    @property
    def verified_tool_artifacts(self) -> tuple[ResolvedToolArtifact, ...]:
        """Return only artifacts co-sourced from the trusted image inspection."""

        return self.image.verified_tool_artifacts


@dataclass(frozen=True)
class FormalMemoryMechanismFactory:
    """Create a fresh mechanism declaration source for every scheduled BenchmarkRun."""

    mechanism_id: str
    configuration_sha256: str
    create: MemoryMechanismFactory

    def __post_init__(self) -> None:
        validate_stable_identifier("mechanism_id", self.mechanism_id)
        _require_sha256("configuration_sha256", self.configuration_sha256)
        if not callable(self.create):
            raise ValueError("create must be a MemoryMechanism factory")


@dataclass(frozen=True)
class FormalEvaluatorCatalogRoute:
    binding_id: str
    scenario_id: str
    repository_revisions: tuple[str, ...]
    image: TrustedContainerImageAdmission
    resources: EvaluatorResourceProfile

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator catalog binding_id", self.binding_id)
        validate_stable_identifier("evaluator catalog scenario_id", self.scenario_id)
        if (
            type(self.repository_revisions) is not tuple
            or not self.repository_revisions
            or any(
                len(value) != 40
                or any(character not in "0123456789abcdef" for character in value)
                for value in self.repository_revisions
            )
            or len(self.repository_revisions) != len(set(self.repository_revisions))
        ):
            raise ValueError("repository_revisions must be unique exact Git object ids")
        if type(self.image) is not TrustedContainerImageAdmission:
            raise ValueError("image must be a TrustedContainerImageAdmission")
        if type(self.resources) is not EvaluatorResourceProfile:
            raise ValueError("resources must be an EvaluatorResourceProfile")


@dataclass(frozen=True)
class FormalEvaluatorCatalog:
    catalog_id: str
    content_sha256: str
    evaluator_id: str
    configuration_sha256: str
    routes: tuple[FormalEvaluatorCatalogRoute, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator catalog_id", self.catalog_id)
        validate_stable_identifier("evaluator catalog evaluator_id", self.evaluator_id)
        _require_sha256("evaluator catalog content_sha256", self.content_sha256)
        _require_sha256(
            "evaluator catalog configuration_sha256",
            self.configuration_sha256,
        )
        _require_unique_typed_entries(
            "evaluator catalog routes",
            self.routes,
            FormalEvaluatorCatalogRoute,
            lambda entry: entry.binding_id,
        )
        identities = tuple(
            (route.scenario_id, revision)
            for route in self.routes
            for revision in route.repository_revisions
        )
        if len(identities) != len(set(identities)):
            raise ValueError("evaluator catalog routes must not overlap")


@dataclass(frozen=True)
class FormalExperimentAdmissionRequest:
    """All credential-free inputs required to admit one complete planned experiment."""

    planned_experiment: PlannedExperiment
    agents: tuple[FormalAgentRuntime, ...]
    memory_mechanisms: tuple[FormalMemoryMechanismFactory, ...]
    execution_environment: ExecutionEnvironmentRuntimeDeclaration
    evaluator_id: str | None = None
    evaluator_configuration_sha256: str | None = None
    evaluator_image: TrustedContainerImageAdmission | None = None
    evaluator_catalog: FormalEvaluatorCatalog | None = None

    def __post_init__(self) -> None:
        if type(self.planned_experiment) is not PlannedExperiment:
            raise ValueError("planned_experiment must be a PlannedExperiment")
        _require_unique_typed_entries(
            "agents",
            self.agents,
            FormalAgentRuntime,
            lambda entry: entry.coding_agent_id,
        )
        _require_unique_typed_entries(
            "memory_mechanisms",
            self.memory_mechanisms,
            FormalMemoryMechanismFactory,
            lambda entry: entry.mechanism_id,
        )
        if type(self.execution_environment) is not ExecutionEnvironmentRuntimeDeclaration:
            raise ValueError(
                "execution_environment must be an ExecutionEnvironmentRuntimeDeclaration"
            )
        flat_present = any(
            value is not None
            for value in (
                self.evaluator_id,
                self.evaluator_configuration_sha256,
                self.evaluator_image,
            )
        )
        if flat_present == (self.evaluator_catalog is not None):
            raise ValueError("request must declare exactly one evaluator or evaluator catalog")
        if flat_present:
            assert self.evaluator_id is not None
            assert self.evaluator_configuration_sha256 is not None
            validate_stable_identifier("evaluator_id", self.evaluator_id)
            _require_sha256(
                "evaluator_configuration_sha256",
                self.evaluator_configuration_sha256,
            )
            if type(self.evaluator_image) is not TrustedContainerImageAdmission:
                raise ValueError("evaluator_image must be a TrustedContainerImageAdmission")
        elif type(self.evaluator_catalog) is not FormalEvaluatorCatalog:
            raise ValueError("evaluator_catalog must be a FormalEvaluatorCatalog")


@dataclass(frozen=True)
class FormalExperimentAdmission:
    """Opaque proof that every scheduled run passed the plan-wide static gates."""

    planned_experiment: PlannedExperiment
    agents: tuple[FormalAgentRuntime, ...]
    memory_mechanisms: tuple[FormalMemoryMechanismFactory, ...]
    evaluator_image: TrustedContainerImageAdmission | None
    runtime_declaration: FormalRuntimeDeclaration
    evaluator_catalog: FormalEvaluatorCatalog | None = None
    _admission_token: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._admission_token != _formal_admission_token(
            self.planned_experiment,
            self.agents,
            self.memory_mechanisms,
            self.evaluator_image,
            self.evaluator_catalog,
            self.runtime_declaration,
        ):
            raise TypeError("FormalExperimentAdmission must be created by admit_formal_experiment")


def _formal_admission_token(
    planned_experiment: PlannedExperiment,
    agents: tuple[FormalAgentRuntime, ...],
    memory_mechanisms: tuple[FormalMemoryMechanismFactory, ...],
    evaluator_image: TrustedContainerImageAdmission | None,
    evaluator_catalog: FormalEvaluatorCatalog | None,
    runtime_declaration: FormalRuntimeDeclaration,
) -> tuple[object, int, tuple[int, ...], tuple[int, ...], int, int, int]:
    return (
        _FORMAL_ADMISSION_TOKEN,
        id(planned_experiment),
        tuple(id(agent) for agent in agents),
        tuple(id(mechanism) for mechanism in memory_mechanisms),
       id(evaluator_image),
        id(evaluator_catalog),
        id(runtime_declaration),
    )


def admit_formal_experiment(
    request: FormalExperimentAdmissionRequest,
) -> FormalExperimentAdmission:
    """Admit the whole plan without credentials, run records, or position journals.

    A later formal executor must require ``FormalExperimentAdmission`` rather than a
    bare ``PlannedExperiment``.  This module deliberately has no RunRecorder or
    execution callback, so a failed gate cannot append PolicyResolutionRecord,
    PositionReached, or any other run evidence.
    """

    if type(request) is not FormalExperimentAdmissionRequest:
        raise TypeError("request must be a FormalExperimentAdmissionRequest")
    planned = request.planned_experiment
    if planned.plan.max_replacement_blocks > 0:
        raise FormalExperimentAdmissionError(
            "replacement blocks are not implemented; max_replacement_blocks must be zero"
        )

    agents = {runtime.coding_agent_id: runtime for runtime in request.agents}
    mechanisms = {mechanism.mechanism_id: mechanism for mechanism in request.memory_mechanisms}
    _require_exact_runtime_coverage(planned, agents, mechanisms)
    runtime_declaration = describe_formal_runtime(
        planned,
        agents=request.agents,
        memory_mechanisms=request.memory_mechanisms,
        evaluator_id=request.evaluator_id,
        evaluator_configuration_sha256=request.evaluator_configuration_sha256,
        evaluator_image=request.evaluator_image,
        evaluator_catalog=request.evaluator_catalog,
        execution_environment=request.execution_environment,
    )

    return FormalExperimentAdmission(
        planned_experiment=planned,
        agents=request.agents,
        memory_mechanisms=request.memory_mechanisms,
        evaluator_image=request.evaluator_image,
        runtime_declaration=runtime_declaration,
        evaluator_catalog=request.evaluator_catalog,
        _admission_token=_formal_admission_token(
            planned,
            request.agents,
            request.memory_mechanisms,
            request.evaluator_image,
            request.evaluator_catalog,
            runtime_declaration,
        ),
    )


def describe_formal_runtime(
    planned: PlannedExperiment,
    *,
    agents: tuple[FormalAgentRuntime, ...],
    memory_mechanisms: tuple[FormalMemoryMechanismFactory, ...],
    execution_environment: ExecutionEnvironmentRuntimeDeclaration,
    evaluator_id: str | None = None,
    evaluator_configuration_sha256: str | None = None,
    evaluator_image: TrustedContainerImageAdmission | None = None,
    evaluator_catalog: FormalEvaluatorCatalog | None = None,
) -> FormalRuntimeDeclaration:
    """Derive canonical authorization data from the exact formal runtime bindings."""

    if type(planned) is not PlannedExperiment:
        raise TypeError("planned must be a PlannedExperiment")
    _require_unique_typed_entries(
        "agents",
        agents,
        FormalAgentRuntime,
        lambda entry: entry.coding_agent_id,
    )
    _require_unique_typed_entries(
        "memory_mechanisms",
        memory_mechanisms,
        FormalMemoryMechanismFactory,
        lambda entry: entry.mechanism_id,
    )
    if type(execution_environment) is not ExecutionEnvironmentRuntimeDeclaration:
        raise ValueError("execution_environment must be an ExecutionEnvironmentRuntimeDeclaration")
    flat_present = any(
        value is not None
        for value in (evaluator_id, evaluator_configuration_sha256, evaluator_image)
    )
    if flat_present == (evaluator_catalog is not None):
        raise ValueError("formal runtime must declare exactly one evaluator or catalog")
    if flat_present:
        assert evaluator_id is not None
        assert evaluator_configuration_sha256 is not None
        validate_stable_identifier("evaluator_id", evaluator_id)
        _require_sha256("evaluator_configuration_sha256", evaluator_configuration_sha256)
        if type(evaluator_image) is not TrustedContainerImageAdmission:
            raise ValueError("evaluator_image must be a TrustedContainerImageAdmission")
    else:
        if type(evaluator_catalog) is not FormalEvaluatorCatalog:
            raise ValueError("evaluator_catalog must be a FormalEvaluatorCatalog")
        _require_exact_evaluator_catalog_coverage(planned, evaluator_catalog)

    mechanism_by_id = {mechanism.mechanism_id: mechanism for mechanism in memory_mechanisms}
    agent_by_id = {agent.coding_agent_id: agent for agent in agents}
    _require_exact_runtime_coverage(
        planned,
        agent_by_id,
        mechanism_by_id,
    )
    scenarios = _require_unchanged_scenarios(planned)
    variants = {variant.variant_id: variant for variant in planned.plan.variants}
    hook_dispatches: list[FormalHookDispatchDeclaration] = []
    tool_mediators: list[FormalToolMediatorDeclaration] = []
    for scheduled_run in planned.schedule.runs:
        run_hook_dispatches, run_tool_mediators = _require_run_setup_declarations(
            run_id=scheduled_run.run_id,
            scenario=scenarios[scheduled_run.scenario_id],
            runtime=agent_by_id[scheduled_run.coding_agent_id],
            mechanism_factory=mechanism_by_id[variants[scheduled_run.variant_id].mechanism_id],
            execution_environment=execution_environment,
        )
        hook_dispatches.extend(run_hook_dispatches)
        tool_mediators.extend(run_tool_mediators)
    if tool_mediators:
        _require_harness_tool_mediator_profile(execution_environment)
    runtime = FormalRuntimeDeclaration(
        coding_agents=tuple(
            CodingAgentRuntimeDeclaration(
                coding_agent_id=agent.coding_agent_id,
                provider_id=agent.provider_id,
                model_id=agent.model_id,
                model_request_parameters=agent.model_request_parameters,
                image=_runtime_image_declaration(agent.image),
            )
            for agent in sorted(agents, key=lambda value: value.coding_agent_id)
        ),
        evaluator=(
            None
            if evaluator_catalog is not None
            else EvaluatorRuntimeDeclaration(
                evaluator_id=evaluator_id,
                configuration_sha256=evaluator_configuration_sha256,
                image=_runtime_image_declaration(evaluator_image),
            )
        ),
        execution_environment=execution_environment,
        mechanisms=tuple(
            MechanismRuntimeDeclaration(
                mechanism_id=mechanism.mechanism_id,
                configuration_sha256=mechanism.configuration_sha256,
            )
            for mechanism in sorted(
                memory_mechanisms,
                key=lambda value: value.mechanism_id,
            )
        ),
        variants=tuple(
            VariantRuntimeDeclaration(
                variant_id=variant.variant_id,
                mechanism_id=variant.mechanism_id,
                configuration_sha256=_variant_configuration_sha256(
                    variant_id=variant.variant_id,
                    mechanism_id=variant.mechanism_id,
                    role=variant.role.value,
                    mechanism_configuration_sha256=mechanism_by_id[
                        variant.mechanism_id
                    ].configuration_sha256,
                ),
            )
            for variant in sorted(
                planned.plan.variants,
                key=lambda value: value.variant_id,
            )
        ),
        hook_dispatches=tuple(sorted(hook_dispatches, key=lambda value: value.identity)),
        tool_mediators=tuple(sorted(tool_mediators, key=lambda value: value.identity)),
        evaluator_catalog=(
            None
            if evaluator_catalog is None
            else EvaluatorCatalogRuntimeDeclaration(
                catalog_id=evaluator_catalog.catalog_id,
                content_sha256=evaluator_catalog.content_sha256,
                evaluator_id=evaluator_catalog.evaluator_id,
                configuration_sha256=evaluator_catalog.configuration_sha256,
                routes=tuple(
                    EvaluatorCatalogRouteRuntimeDeclaration(
                        binding_id=route.binding_id,
                        scenario_id=route.scenario_id,
                        repository_revisions=route.repository_revisions,
                        image=_runtime_image_declaration(route.image),
                        resources=route.resources,
                    )
                    for route in evaluator_catalog.routes
                ),
            )
        ),
    )
    return runtime


def _require_exact_evaluator_catalog_coverage(
    planned: PlannedExperiment,
    catalog: FormalEvaluatorCatalog,
) -> None:
    expected = {
        (scenario.scenario_id, task.repository_source.revision)
        for scenario in planned.expanded_suite.repository_scenarios
        for task in scenario.coding_tasks
        if task.repository_source is not None
    }
    task_count = sum(
        len(scenario.coding_tasks)
        for scenario in planned.expanded_suite.repository_scenarios
    )
    observed = {
        (route.scenario_id, revision)
        for route in catalog.routes
        for revision in route.repository_revisions
    }
    if len(expected) != task_count or observed != expected:
        raise FormalExperimentAdmissionError(
            "evaluator catalog must exactly cover every planned CodingTask repository revision"
        )


def _runtime_image_declaration(
    image: TrustedContainerImageAdmission,
) -> RuntimeContainerImageDeclaration:
    return RuntimeContainerImageDeclaration(
        reference=image.image_reference,
        content_id=image.image_content_id,
        platform=image.platform,
        python_version=image.python_version,
        node_version=image.node_version,
        cli_versions=tuple(
            RuntimeCliVersionPin(
                cli_id=value.cli_id,
                executable_path=str(value.executable_path),
                version=value.version,
            )
            for value in sorted(image.cli_versions, key=lambda item: item.cli_id)
        ),
        dependency_versions=tuple(
            RuntimeDependencyVersionPin(name=value.name, version=value.version)
            for value in sorted(
                image.dependency_versions,
                key=lambda item: item.name,
            )
        ),
        tools=tuple(
            RuntimeToolPin(
                evidence_id=value.evidence_id,
                executable=value.executable,
                version=value.version,
                source_revision=value.source_revision,
                container_path=str(value.container_path),
                content_sha256=value.content_sha256,
            )
            for value in sorted(
                image.verified_tool_artifacts,
                key=lambda item: item.evidence_id,
            )
        ),
    )


def _variant_configuration_sha256(
    *,
    variant_id: str,
    mechanism_id: str,
    role: str,
    mechanism_configuration_sha256: str,
) -> str:
    encoded = json.dumps(
        {
            "mechanism_configuration_sha256": mechanism_configuration_sha256,
            "mechanism_id": mechanism_id,
            "role": role,
            "variant_id": variant_id,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _require_exact_runtime_coverage(
    planned: PlannedExperiment,
    agents: dict[str, FormalAgentRuntime],
    mechanisms: dict[str, FormalMemoryMechanismFactory],
) -> None:
    planned_agent_ids = set(planned.plan.coding_agent_ids)
    if set(agents) != planned_agent_ids:
        raise FormalExperimentAdmissionError(
            "agent admission entries must exactly cover the planned CodingAgents"
        )
    planned_mechanism_ids = {variant.mechanism_id for variant in planned.plan.variants}
    if set(mechanisms) != planned_mechanism_ids:
        raise FormalExperimentAdmissionError(
            "mechanism admission entries must exactly cover the planned Variants"
        )


def _require_unchanged_scenarios(
    planned: PlannedExperiment,
) -> dict[str, RepositoryScenario]:
    expected_hashes = {
        reference.scenario_id: reference.content_sha256
        for reference in planned.expanded_suite.suite.repository_scenarios
    }
    scenarios = {
        scenario.scenario_id: scenario for scenario in planned.expanded_suite.repository_scenarios
    }
    if set(scenarios) != set(planned.plan.scenario_ids):
        raise FormalExperimentAdmissionError(
            "scenario admission must exactly cover the selected ExperimentPlan scenarios"
        )
    for scenario in scenarios.values():
        try:
            reloaded = load_repository_scenario(scenario.bundle_root)
        except (OSError, ValueError) as error:
            raise FormalExperimentAdmissionError(
                f"scenario admission failed for {scenario.scenario_id}: {error}"
            ) from error
        try:
            observed_hash = calculate_scenario_content_hash(scenario.bundle_root)
        except (OSError, ValueError) as error:
            raise FormalExperimentAdmissionError(
                f"scenario content admission failed for {scenario.scenario_id}: {error}"
            ) from error
        expected_hash = expected_hashes.get(scenario.scenario_id)
        if expected_hash is None or not hmac.compare_digest(observed_hash, expected_hash):
            raise FormalExperimentAdmissionError(
                f"scenario content hash changed after planning: {scenario.scenario_id}"
            )
        if reloaded != scenario:
            raise FormalExperimentAdmissionError(
                f"scenario declarations changed after planning: {scenario.scenario_id}"
            )
    return scenarios


def _require_run_setup_declarations(
    *,
    run_id: str,
    scenario: RepositoryScenario,
    runtime: FormalAgentRuntime,
    mechanism_factory: FormalMemoryMechanismFactory,
    execution_environment: ExecutionEnvironmentRuntimeDeclaration,
) -> tuple[
    tuple[FormalHookDispatchDeclaration, ...],
    tuple[FormalToolMediatorDeclaration, ...],
]:
    try:
        mechanism = mechanism_factory.create()
    except Exception as error:
        raise FormalExperimentAdmissionError(
            f"mechanism admission factory failed for {mechanism_factory.mechanism_id}: {error}"
        ) from error
    if not isinstance(mechanism, MemoryMechanism):
        raise FormalExperimentAdmissionError(
            f"mechanism admission factory did not return MemoryMechanism: "
            f"{mechanism_factory.mechanism_id}"
        )
    selected_mechanism_id = getattr(mechanism, "mechanism_id", None)
    if selected_mechanism_id != mechanism_factory.mechanism_id:
        raise FormalExperimentAdmissionError(
            "mechanism admission identity does not match its factory"
        )
    capabilities = runtime.agent.capabilities
    if type(capabilities) is not frozenset or any(
        type(capability) is not AgentCapability for capability in capabilities
    ):
        raise FormalExperimentAdmissionError(
            f"Agent capabilities are not a typed frozen set: {runtime.coding_agent_id}"
        )

    memory_state_view = MemoryStateView(())
    known_scope_ids: list[str] = []
    hook_dispatches: list[FormalHookDispatchDeclaration] = []
    tool_mediators: list[FormalToolMediatorDeclaration] = []
    for coding_task in scenario.coding_tasks:
        try:
            setup_plan = mechanism.build_coding_task_setup(
                MemorySetupContext(
                    benchmark_run_id=run_id,
                    scenario_id=scenario.scenario_id,
                    coding_task_id=coding_task.coding_task_id,
                    task_position=coding_task.position,
                    public_task_specification=coding_task.specification,
                    agent_capabilities=capabilities,
                    memory_state_view=memory_state_view,
                )
            )
        except Exception as error:
            raise FormalExperimentAdmissionError(
                f"mechanism setup declaration failed for {mechanism_factory.mechanism_id}: {error}"
            ) from error
        _require_setup_plan_identity(
            setup_plan,
            mechanism_id=mechanism_factory.mechanism_id,
            coding_task_id=coding_task.coding_task_id,
        )
        missing_capabilities = setup_plan.required_agent_capabilities - capabilities
        if missing_capabilities:
            rendered = ", ".join(sorted(capability.value for capability in missing_capabilities))
            raise FormalExperimentAdmissionError(
                f"Agent {runtime.coding_agent_id} is missing required capabilities: {rendered}"
            )
        resolved_hooks = _require_renderable_agent_setup(runtime, setup_plan.contributions)
        if any(
            resolved_hook.dispatch_policy.provider_id != runtime.provider_id
            for _, resolved_hook in resolved_hooks
        ):
            raise FormalExperimentAdmissionError(
                "resolved hook provider identity must match FormalAgentRuntime"
            )
        hook_dispatches.extend(
            FormalHookDispatchDeclaration(
                run_id=run_id,
                coding_task_id=coding_task.coding_task_id,
                coding_agent_id=runtime.coding_agent_id,
                mechanism_id=mechanism_factory.mechanism_id,
                contribution_id=contribution_id,
                resolved_hook=resolved_hook,
            )
            for contribution_id, resolved_hook in resolved_hooks
        )
        if any(
            isinstance(contribution, AgentHookBundle) for contribution in setup_plan.contributions
        ):
            _require_harness_hook_relay_profile(execution_environment)
        try:
            require_exact_tool_bundle_artifacts(
                setup_plan.contributions,
                runtime.verified_tool_artifacts,
            )
        except (FilesystemContributionError, ValueError) as error:
            raise FormalExperimentAdmissionError(str(error)) from error
        for contribution in setup_plan.contributions:
            if not isinstance(contribution, ToolBundle):
                continue
            (artifact,) = tuple(
                candidate
                for candidate in runtime.verified_tool_artifacts
                if candidate.executable == contribution.executable
                and candidate.version == contribution.version
                and candidate.source_revision == contribution.source_revision
            )
            try:
                descriptor = resolve_authoritative_tool_descriptor(contribution, artifact)
            except (FilesystemContributionError, TypeError, ValueError) as error:
                raise FormalExperimentAdmissionError(str(error)) from error
            tool_mediators.append(
                FormalToolMediatorDeclaration(
                    run_id=run_id,
                    coding_task_id=coding_task.coding_task_id,
                    coding_agent_id=runtime.coding_agent_id,
                    mechanism_id=mechanism_factory.mechanism_id,
                    descriptor=descriptor,
                )
            )
        for scope in setup_plan.state_scopes:
            if scope.scope_id not in known_scope_ids:
                known_scope_ids.append(scope.scope_id)
        memory_state_view = MemoryStateView(
            tuple(MemoryStateScopeView(scope_id, None) for scope_id in known_scope_ids)
        )
    return tuple(hook_dispatches), tuple(tool_mediators)


def _require_harness_tool_mediator_profile(
    execution_environment: ExecutionEnvironmentRuntimeDeclaration,
) -> None:
    profile = execution_environment.tool_mediator_profile
    if profile.contract_id != HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID or not hmac.compare_digest(
        profile.content_sha256,
        HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
    ):
        raise FormalExperimentAdmissionError(
            "ToolBundle requires the exact harness-owned tool mediator runtime profile"
        )


def _require_harness_hook_relay_profile(
    execution_environment: ExecutionEnvironmentRuntimeDeclaration,
) -> None:
    profile = execution_environment.hook_relay_profile
    if profile.contract_id != HARNESS_HOOK_RELAY_IMPLEMENTATION_ID or not hmac.compare_digest(
        profile.content_sha256,
        HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
    ):
        raise FormalExperimentAdmissionError(
            "AgentHookBundle requires the exact harness-owned hook dispatch relay profile"
        )


def _require_renderable_agent_setup(
    runtime: FormalAgentRuntime,
    contributions: tuple[object, ...],
) -> tuple[tuple[str, ResolvedAgentHook], ...]:
    renderable = tuple(
        contribution
        for contribution in contributions
        if isinstance(contribution, (AgentInstructions, SkillBundle, AgentHookBundle))
    )
    if not renderable:
        return ()
    try:
        renderer = runtime.agent.setup_renderer
    except Exception as error:
        raise FormalExperimentAdmissionError(
            f"Agent setup renderer is unavailable for {runtime.coding_agent_id}: {error}"
        ) from error
    if not isinstance(renderer, AgentSetupRenderer):
        raise FormalExperimentAdmissionError(
            f"Agent setup renderer is unavailable for {runtime.coding_agent_id}"
        )
    try:
        resolved_hooks: list[tuple[str, ResolvedAgentHook]] = []
        for contribution in renderable:
            if isinstance(contribution, AgentInstructions):
                renderer.render_instructions(contribution)
            elif isinstance(contribution, SkillBundle):
                renderer.render_skill_bundle(contribution)
            else:
                rendered = renderer.render_hook_bundle(contribution)
                if type(rendered) is not RenderedAgentHookBundle:
                    raise FormalExperimentAdmissionError(
                        "Agent setup renderer returned an invalid hook bundle"
                    )
                for hook in rendered.resolved_hooks:
                    require_formal_hook_dispatch_admission(hook.dispatch_policy)
                    resolved_hooks.append((contribution.contribution_id, hook))
    except HookDispatchAdmissionError as error:
        raise FormalExperimentAdmissionError(str(error)) from error
    except Exception as error:
        raise FormalExperimentAdmissionError(
            f"Agent setup renderer rejected {runtime.coding_agent_id}: {error}"
        ) from error
    return tuple(resolved_hooks)


def _require_setup_plan_identity(
    setup_plan: object,
    *,
    mechanism_id: str,
    coding_task_id: str,
) -> None:
    if type(setup_plan) is not MemorySetupPlan:
        raise FormalExperimentAdmissionError(
            "MemoryMechanism must return the exact immutable MemorySetupPlan type"
        )
    if setup_plan.mechanism_id != mechanism_id:
        raise FormalExperimentAdmissionError(
            "MemorySetupPlan mechanism identity does not match the selected mechanism"
        )
    if setup_plan.coding_task_id != coding_task_id:
        raise FormalExperimentAdmissionError(
            "MemorySetupPlan CodingTask identity does not match the planned CodingTask"
        )


def _require_unique_typed_entries(
    label: str,
    entries: object,
    entry_type: type,
    identity: Callable[[object], str],
) -> None:
    if (
        type(entries) is not tuple
        or not entries
        or any(type(entry) is not entry_type for entry in entries)
    ):
        raise ValueError(f"{label} must be a non-empty tuple of {entry_type.__name__} values")
    identities = tuple(identity(entry) for entry in entries)
    if len(identities) != len(set(identities)):
        raise ValueError(f"{label} identities must be unique")


def _require_sha256(name: str, value: object) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")
