"""Small composition root for formal experiment admission and execution."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from agent_memory_lab.authentication import OfficialOAuthMaterializationContract
from agent_memory_lab.authentication.official_oauth import OfficialOAuthUserInteraction
from agent_memory_lab.execution.container_image_admission import (
    TrustedContainerImageAdmission,
)
from agent_memory_lab.experiment_orchestrator.execute_experiment import (
    FormalExperimentExecutionResult,
    FormalExperimentPauseBlockedExecutionResult,
    FormalExperimentPausedExecutionResult,
    execute_experiment,
    resume_experiment,
)
from agent_memory_lab.experiment_orchestrator.execute_run import (
    FormalRunEnvironmentFactory,
    FormalRunEnvironmentRequest,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalAgentRuntime,
    FormalEvaluatorCatalog,
    FormalExperimentAdmission,
    FormalExperimentAdmissionError,
    FormalExperimentAdmissionRequest,
    FormalMemoryMechanismFactory,
    admit_formal_experiment,
    describe_formal_runtime,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import PlannedExperiment
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
)
from agent_memory_lab.interfaces.evaluator import Evaluator
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironment
from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile
from agent_memory_lab.models.experiment import (
    ExecutionEnvironmentRuntimeDeclaration,
    FormalRuntimeDeclaration,
)
from agent_memory_lab.models.immutability import is_deeply_immutable
from agent_memory_lab.models.memory import validate_stable_identifier


@dataclass(frozen=True)
class ExecutionAgentImageBinding:
    """One real admitted agent image retained by the environment construction spec."""

    coding_agent_id: str
    image: TrustedContainerImageAdmission

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_agent_id", self.coding_agent_id)
        if type(self.image) is not TrustedContainerImageAdmission:
            raise ValueError("image must be a TrustedContainerImageAdmission")


@dataclass(frozen=True)
class ExecutionEvaluatorBinding:
    """The real immutable evaluator and image used by environment construction."""

    evaluator_id: str
    configuration_sha256: str
    image: TrustedContainerImageAdmission
    evaluator: Evaluator

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator_id", self.evaluator_id)
        if (
            not isinstance(self.configuration_sha256, str)
            or len(self.configuration_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.configuration_sha256)
        ):
            raise ValueError("configuration_sha256 must be a lowercase SHA-256 digest")
        if type(self.image) is not TrustedContainerImageAdmission:
            raise ValueError("image must be a TrustedContainerImageAdmission")
        if not isinstance(self.evaluator, Evaluator):
            raise ValueError("evaluator must implement Evaluator")
        if not is_deeply_immutable(self.evaluator):
            raise ValueError("evaluator must be deeply immutable")


@dataclass(frozen=True)
class ExecutionEvaluatorCatalogBinding:
    """A real immutable evaluator plus its exact admitted image catalog."""

    catalog: FormalEvaluatorCatalog
    evaluator: Evaluator

    def __post_init__(self) -> None:
        if type(self.catalog) is not FormalEvaluatorCatalog:
            raise ValueError("catalog must be a FormalEvaluatorCatalog")
        if not isinstance(self.evaluator, Evaluator):
            raise ValueError("evaluator must implement Evaluator")
        if not is_deeply_immutable(self.evaluator):
            raise ValueError("evaluator must be deeply immutable")

    @property
    def evaluator_id(self) -> str:
        return self.catalog.evaluator_id

    @property
    def configuration_sha256(self) -> str:
        return self.catalog.configuration_sha256


@dataclass(frozen=True)
class ExecutionEnvironmentConstructionSpec:
    """All non-secret values a formal environment factory may retain and consume."""

    declaration: ExecutionEnvironmentRuntimeDeclaration
    agent_images: tuple[ExecutionAgentImageBinding, ...]
    evaluator: ExecutionEvaluatorBinding | ExecutionEvaluatorCatalogBinding
    gateway_profiles: tuple[ProductionGatewayProfile, ...] = ()
    credential_materialization_contracts: tuple[OfficialOAuthMaterializationContract, ...] = ()
    official_oauth_user_interaction: OfficialOAuthUserInteraction | None = None
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration | None = None

    def __post_init__(self) -> None:
        if type(self.declaration) is not ExecutionEnvironmentRuntimeDeclaration:
            raise ValueError("declaration must be an ExecutionEnvironmentRuntimeDeclaration")
        if (
            type(self.agent_images) is not tuple
            or not self.agent_images
            or any(type(value) is not ExecutionAgentImageBinding for value in self.agent_images)
        ):
            raise ValueError(
                "agent_images must be a non-empty tuple of ExecutionAgentImageBinding values"
            )
        identities = tuple(value.coding_agent_id for value in self.agent_images)
        if len(identities) != len(set(identities)):
            raise ValueError("agent image identities must be unique")
        if identities != tuple(sorted(identities)):
            raise ValueError("agent_images must use canonical coding_agent_id order")
        if type(self.evaluator) not in (
            ExecutionEvaluatorBinding,
            ExecutionEvaluatorCatalogBinding,
        ):
            raise ValueError("evaluator must be an exact execution evaluator binding")
        if type(self.gateway_profiles) is not tuple or any(
            type(value) is not ProductionGatewayProfile for value in self.gateway_profiles
        ):
            raise ValueError("gateway_profiles must contain ProductionGatewayProfile values")
        profile_ids = tuple(value.coding_agent_id for value in self.gateway_profiles)
        if profile_ids != tuple(sorted(set(profile_ids))):
            raise ValueError("gateway_profiles must use canonical unique CodingAgent order")
        if type(self.credential_materialization_contracts) is not tuple or any(
            type(value) is not OfficialOAuthMaterializationContract
            for value in self.credential_materialization_contracts
        ):
            raise ValueError(
                "credential_materialization_contracts must contain official OAuth contracts"
            )
        providers = tuple(
            value.provider.value for value in self.credential_materialization_contracts
        )
        if providers != tuple(sorted(set(providers))):
            raise ValueError(
                "credential_materialization_contracts must use canonical unique provider order"
            )
        interaction = self.official_oauth_user_interaction
        if interaction is not None and not all(
            callable(getattr(interaction, name, None))
            for name in (
                "open_official_url",
                "read_claude_one_time_handoff",
                "present_codex_device_code",
            )
        ):
            raise ValueError(
                "official_oauth_user_interaction must implement explicit OAuth interaction"
            )
        project_source = self.project_oauth_source
        if (
            project_source is not None
            and type(project_source) is not ProjectOAuthSourceRuntimeConfiguration
        ):
            raise ValueError(
                "project_oauth_source must be a " "ProjectOAuthSourceRuntimeConfiguration or None"
            )
        expected_source_profile = None if project_source is None else project_source.profile
        if self.declaration.project_oauth_source_profile != expected_source_profile:
            raise ValueError(
                "declaration project OAuth source profile must match its "
                "construction configuration"
            )
        if project_source is not None and (
            self.credential_materialization_contracts or interaction is not None
        ):
            raise ValueError(
                "project OAuth source cannot retain legacy credential "
                "materializers or user interaction"
            )


@runtime_checkable
class ExecutionEnvironmentRuntimeFactory(Protocol):
    """One immutable source of both environment construction and authorization data."""

    @property
    def implementation_id(self) -> str:
        ...

    @property
    def implementation_version(self) -> str:
        ...

    @property
    def construction_spec(self) -> ExecutionEnvironmentConstructionSpec:
        ...

    @property
    def declaration(self) -> ExecutionEnvironmentRuntimeDeclaration:
        ...

    def preflight_before_artifact_creation(self) -> None:
        ...

    def create(self, request: FormalRunEnvironmentRequest) -> ExecutionEnvironment:
        ...


@dataclass(frozen=True)
class FormalRuntimeBindings:
    """The already-implemented runtime inputs required by formal admission.

    This is deliberately not a provider abstraction.  It groups the concrete values
    already consumed by ``FormalExperimentAdmissionRequest`` and ``execute_experiment``
    so the CLI cannot enter the executor with a partial runtime composition.
    """

    agents: tuple[FormalAgentRuntime, ...]
    memory_mechanisms: tuple[FormalMemoryMechanismFactory, ...]
    execution_environment_runtime: ExecutionEnvironmentRuntimeFactory

    def __post_init__(self) -> None:
        runtime = self.execution_environment_runtime
        if not isinstance(runtime, ExecutionEnvironmentRuntimeFactory):
            raise ValueError(
                "execution_environment_runtime must provide construction_spec, declaration, "
                "and create"
            )
        if not is_dataclass(runtime) or tuple(field.name for field in fields(runtime)) != (
            "construction_spec",
        ):
            raise ValueError(
                "execution environment construction configuration must be represented "
                "only by its construction_spec"
            )
        parameters = getattr(type(runtime), "__dataclass_params__", None)
        if parameters is None or not parameters.frozen:
            raise ValueError("execution_environment_runtime must be frozen")
        if type(runtime.construction_spec) is not ExecutionEnvironmentConstructionSpec:
            raise ValueError(
                "execution_environment_runtime construction_spec must be an "
                "ExecutionEnvironmentConstructionSpec"
            )
        if type(runtime.declaration) is not ExecutionEnvironmentRuntimeDeclaration:
            raise ValueError(
                "execution_environment_runtime declaration must be an "
                "ExecutionEnvironmentRuntimeDeclaration"
            )
        if runtime.declaration != runtime.construction_spec.declaration:
            raise ValueError("execution_environment_runtime declaration must derive from its spec")
        if (
            runtime.declaration.implementation_id != runtime.implementation_id
            or runtime.declaration.implementation_version != runtime.implementation_version
        ):
            raise ValueError(
                "execution_environment_runtime implementation identity must match its declaration"
            )
        expected_agent_images = tuple(
            ExecutionAgentImageBinding(agent.coding_agent_id, agent.image)
            for agent in sorted(self.agents, key=lambda value: value.coding_agent_id)
        )
        if runtime.construction_spec.agent_images != expected_agent_images:
            raise ValueError(
                "execution environment construction agent images must match FormalAgentRuntime"
            )


def load_formal_runtime_bindings(
    planned_experiment: PlannedExperiment,
    *,
    runtime_loader: Callable[[PlannedExperiment], FormalRuntimeBindings] | None = None,
) -> FormalRuntimeBindings:
    """Use an injected loader or select the repository-owned production default."""

    if runtime_loader is None:
        from agent_memory_lab.cli.production_runtime import load_production_formal_runtime

        runtime_loader = load_production_formal_runtime
    return runtime_loader(planned_experiment)


@dataclass(frozen=True)
class FormalExperimentApplication:
    admission: FormalExperimentAdmission
    artifact_root: Path
    execution_environment_factory: FormalRunEnvironmentFactory
    pre_artifact_runtime_preflight: Callable[[], None]
    recorder_clock: Callable[[], datetime] | None = None
    monotonic_clock: Callable[[], float] = time.monotonic

    def execute(
        self,
    ) -> (
        FormalExperimentExecutionResult
        | FormalExperimentPausedExecutionResult
        | FormalExperimentPauseBlockedExecutionResult
    ):
        return execute_experiment(
            admission=self.admission,
            artifact_root=self.artifact_root,
            execution_environment_factory=self.execution_environment_factory,
            pre_artifact_runtime_preflight=(self.pre_artifact_runtime_preflight),
            recorder_clock=self.recorder_clock,
            monotonic_clock=self.monotonic_clock,
        )

    def resume(
        self,
        *,
        paused_status_path: Path,
        resume_authorization_request_path: Path,
        exact_resume_authorization_sha256: str,
    ) -> (
        FormalExperimentExecutionResult
        | FormalExperimentPausedExecutionResult
        | FormalExperimentPauseBlockedExecutionResult
    ):
        return resume_experiment(
            admission=self.admission,
            artifact_root=self.artifact_root,
            paused_status_path=paused_status_path,
            resume_authorization_request_path=resume_authorization_request_path,
            exact_resume_authorization_sha256=exact_resume_authorization_sha256,
            execution_environment_factory=self.execution_environment_factory,
            pre_artifact_runtime_preflight=self.pre_artifact_runtime_preflight,
            recorder_clock=self.recorder_clock,
            monotonic_clock=self.monotonic_clock,
        )


def _no_pre_artifact_runtime_preflight() -> None:
    """Credential-free applications have no host state to preflight."""


def build_application(
    *,
    admission: FormalExperimentAdmission,
    artifact_root: Path,
    execution_environment_factory: FormalRunEnvironmentFactory,
    pre_artifact_runtime_preflight: Callable[[], None] = _no_pre_artifact_runtime_preflight,
    recorder_clock: Callable[[], datetime] | None = None,
    monotonic_clock: Callable[[], float] = time.monotonic,
) -> FormalExperimentApplication:
    """Bind infrastructure only after the opaque plan-wide admission succeeds."""

    if type(admission) is not FormalExperimentAdmission:
        raise TypeError("admission must be a FormalExperimentAdmission")
    if not isinstance(artifact_root, Path):
        raise TypeError("artifact_root must be a Path")
    if not callable(execution_environment_factory):
        raise TypeError("execution_environment_factory must be callable")
    if not callable(pre_artifact_runtime_preflight):
        raise TypeError("pre_artifact_runtime_preflight must be callable")
    if recorder_clock is not None and not callable(recorder_clock):
        raise TypeError("recorder_clock must be callable or None")
    if not callable(monotonic_clock):
        raise TypeError("monotonic_clock must be callable")
    return FormalExperimentApplication(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=execution_environment_factory,
        pre_artifact_runtime_preflight=pre_artifact_runtime_preflight,
        recorder_clock=recorder_clock,
        monotonic_clock=monotonic_clock,
    )


def admit_and_build_application(
    *,
    planned_experiment: PlannedExperiment,
    authorized_runtime_declaration: FormalRuntimeDeclaration,
    artifact_root: Path,
    runtime_bindings: FormalRuntimeBindings,
    recorder_clock: Callable[[], datetime] | None = None,
    monotonic_clock: Callable[[], float] = time.monotonic,
) -> FormalExperimentApplication:
    """Run the existing plan-wide admission before binding the formal executor."""

    if type(planned_experiment) is not PlannedExperiment:
        raise TypeError("planned_experiment must be a PlannedExperiment")
    if type(runtime_bindings) is not FormalRuntimeBindings:
        raise TypeError("runtime_bindings must be FormalRuntimeBindings")
    if type(authorized_runtime_declaration) is not FormalRuntimeDeclaration:
        raise TypeError("authorized_runtime_declaration must be a FormalRuntimeDeclaration")
    observed_runtime_declaration = build_formal_runtime_declaration(
        planned_experiment,
        runtime_bindings,
    )
    if observed_runtime_declaration != authorized_runtime_declaration:
        raise FormalExperimentAdmissionError(
            "loaded formal runtime does not exactly match the authorized runtime declaration"
        )
    construction_spec = runtime_bindings.execution_environment_runtime.construction_spec
    evaluator = construction_spec.evaluator
    flat_evaluator = evaluator if type(evaluator) is ExecutionEvaluatorBinding else None
    catalog_evaluator = evaluator if type(evaluator) is ExecutionEvaluatorCatalogBinding else None
    admission = admit_formal_experiment(
        FormalExperimentAdmissionRequest(
            planned_experiment=planned_experiment,
            agents=runtime_bindings.agents,
            memory_mechanisms=runtime_bindings.memory_mechanisms,
            execution_environment=observed_runtime_declaration.execution_environment,
            evaluator_id=(None if flat_evaluator is None else flat_evaluator.evaluator_id),
            evaluator_configuration_sha256=(
                None if flat_evaluator is None else flat_evaluator.configuration_sha256
            ),
            evaluator_image=(None if flat_evaluator is None else flat_evaluator.image),
            evaluator_catalog=(None if catalog_evaluator is None else catalog_evaluator.catalog),
        )
    )
    if admission.runtime_declaration != observed_runtime_declaration:
        raise FormalExperimentAdmissionError(
            "formal admission re-resolution changed the authorized runtime declaration"
        )
    return build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=runtime_bindings.execution_environment_runtime.create,
        pre_artifact_runtime_preflight=(
            runtime_bindings.execution_environment_runtime.preflight_before_artifact_creation
        ),
        recorder_clock=recorder_clock,
        monotonic_clock=monotonic_clock,
    )


def build_formal_runtime_declaration(
    planned_experiment: PlannedExperiment,
    runtime_bindings: FormalRuntimeBindings,
) -> FormalRuntimeDeclaration:
    """Describe exactly what the loader would bind, without starting a run."""

    if type(planned_experiment) is not PlannedExperiment:
        raise TypeError("planned_experiment must be a PlannedExperiment")
    if type(runtime_bindings) is not FormalRuntimeBindings:
        raise TypeError("runtime_bindings must be FormalRuntimeBindings")
    evaluator = runtime_bindings.execution_environment_runtime.construction_spec.evaluator
    flat_evaluator = evaluator if type(evaluator) is ExecutionEvaluatorBinding else None
    catalog_evaluator = evaluator if type(evaluator) is ExecutionEvaluatorCatalogBinding else None
    return describe_formal_runtime(
        planned_experiment,
        agents=runtime_bindings.agents,
        memory_mechanisms=runtime_bindings.memory_mechanisms,
        execution_environment=runtime_bindings.execution_environment_runtime.declaration,
        evaluator_id=(None if flat_evaluator is None else flat_evaluator.evaluator_id),
        evaluator_configuration_sha256=(
            None if flat_evaluator is None else flat_evaluator.configuration_sha256
        ),
        evaluator_image=(None if flat_evaluator is None else flat_evaluator.image),
        evaluator_catalog=(None if catalog_evaluator is None else catalog_evaluator.catalog),
    )
