from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import ClassVar

import pytest

from agent_memory_lab.cli.build_application import (
    ExecutionAgentImageBinding,
    ExecutionEnvironmentConstructionSpec,
    ExecutionEvaluatorBinding,
    FormalRuntimeBindings,
    admit_and_build_application,
    build_formal_runtime_declaration,
)
from agent_memory_lab.cli.main import main
from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
    ContainerDependencyVersion,
)
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.execution.tool_mediator import (
    HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
    HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalAgentRuntime,
    FormalExperimentAdmissionError,
    FormalMemoryMechanismFactory,
)
from agent_memory_lab.experiment_orchestrator.manifest import (
    ExperimentManifestWireError,
    build_experiment_manifest,
    decode_experiment_manifest,
    load_experiment_manifest,
    write_experiment_manifest,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.models.agent_setup import ResolvedToolArtifact
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from agent_memory_lab.models.experiment import (
    EvaluatorCatalogRouteRuntimeDeclaration,
    EvaluatorCatalogRuntimeDeclaration,
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    ExperimentManifest,
    FormalExecutionDispatchPolicy,
    ModelRequestParameter,
)
from agent_memory_lab.scheduler.balanced import build_experiment_schedule
from agent_memory_lab.scheduler.formal_lanes import (
    build_formal_execution_lane_protocol,
)
from tests.integration.test_formal_experiment_admission import (
    AdmissionAgent,
    DeclaredSetupMechanism,
    _trusted_image,
    _write_planning_inputs,
)
from tests.support.formal_environment_runtime import (
    formal_environment_runtime_declaration,
    runtime_contract_pin,
)


@dataclass(frozen=True)
class _ManifestOnlyEnvironmentRuntime:
    implementation_id: ClassVar[str] = "docker-declared-gateways"
    implementation_version: ClassVar[str] = "0.1.0"
    construction_spec: ExecutionEnvironmentConstructionSpec

    @property
    def declaration(self) -> ExecutionEnvironmentRuntimeDeclaration:
        return self.construction_spec.declaration

    def preflight_before_artifact_creation(self) -> None:
        """Manifest-only runtimes never touch host runtime state."""

    def create(self, request):
        del request
        raise AssertionError("manifest-only environment factory must not run")


@dataclass(frozen=True)
class _NotReadyManifestEnvironmentRuntime(_ManifestOnlyEnvironmentRuntime):
    def preflight_before_artifact_creation(self) -> None:
        raise ValueError("formal project OAuth source is not READY")


def _runtime_bindings(
    tmp_path: Path,
    *,
    model_id: str,
    agent_content_digest_character: str,
    rich_agent_image: bool = False,
    project_oauth_source_profile: bool = False,
) -> tuple[object, FormalRuntimeBindings]:
    planned = _write_planning_inputs(tmp_path)
    cli_versions = (
        (
            ContainerCliVersion(
                cli_id="codex",
                executable_path=PurePosixPath("/usr/local/bin/codex"),
                version="codex-cli 0.144.1",
            ),
        )
        if rich_agent_image
        else ()
    )
    dependency_versions = (
        (ContainerDependencyVersion(name="agent-memory-lab", version="0.1.0"),)
        if rich_agent_image
        else ()
    )
    artifacts = (
        (
            ResolvedToolArtifact(
                evidence_id="source-tool-evidence",
                executable="memory-tool",
                version="1.2.3",
                source_revision="1" * 40,
                container_path=PurePosixPath("/opt/agent-memory-lab/bin/memory-tool"),
                content_sha256="2" * 64,
            ),
        )
        if rich_agent_image
        else ()
    )
    agent_image = _trusted_image(
        planned,
        label=f"agent-{agent_content_digest_character}",
        image_digest_character="a",
        content_digest_character=agent_content_digest_character,
        artifacts=artifacts,
        cli_versions=cli_versions,
        dependency_versions=dependency_versions,
    )
    evaluator_image = _trusted_image(
        planned,
        label="evaluator",
        image_digest_character="b",
        content_digest_character="d",
    )
    agents = (
        FormalAgentRuntime(
            coding_agent_id="admission-agent",
            provider_id="openai",
            model_id=model_id,
            model_request_parameters=(
                ModelRequestParameter("reasoning_effort", "high"),
                ModelRequestParameter("temperature", 0.0),
            ),
            agent=AdmissionAgent(),
            image=agent_image,
        ),
    )
    project_source = (
        build_project_oauth_source_runtime_configuration(
            helper_executable=Path(
                "/Users/test/.agent-memory-lab/oauth/bin/" "agent-memory-lab-oauth-keychain"
            ),
            helper_content_sha256="9" * 64,
            lock_root=Path("/Users/test/.agent-memory-lab/oauth/locks"),
        )
        if project_oauth_source_profile
        else None
    )
    construction_spec = ExecutionEnvironmentConstructionSpec(
        declaration=replace(
            formal_environment_runtime_declaration(),
            project_oauth_source_profile=(
                project_source.profile if project_source is not None else None
            ),
        ),
        agent_images=(ExecutionAgentImageBinding("admission-agent", agent_image),),
        evaluator=ExecutionEvaluatorBinding(
            evaluator_id="pytest-evaluator",
            configuration_sha256="f" * 64,
            image=evaluator_image,
            evaluator=PytestEvaluator(),
        ),
        project_oauth_source=project_source,
    )
    return planned, FormalRuntimeBindings(
        agents=agents,
        memory_mechanisms=(
            FormalMemoryMechanismFactory(
                mechanism_id="declared-setup",
                configuration_sha256="e" * 64,
                create=DeclaredSetupMechanism,
            ),
        ),
        execution_environment_runtime=_ManifestOnlyEnvironmentRuntime(
            construction_spec=construction_spec,
        ),
    )


def _write_legacy_runtime_manifest(
    manifest: ExperimentManifest,
    destination: Path,
    *,
    schema_version: int,
) -> Path:
    if schema_version not in (3, 4):
        raise ValueError("legacy runtime schema_version must be 3 or 4")
    current_path = destination.with_name(f"{destination.stem}-current.json")
    write_experiment_manifest(manifest, current_path)
    wire = json.loads(current_path.read_text(encoding="utf-8"))
    wire["schema_version"] = schema_version
    wire.pop("execution_lane_protocol")
    destination.write_text(
        json.dumps(wire, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return destination


def test_runtime_bound_manifest_binds_project_oauth_source_profile(
    tmp_path: Path,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
        project_oauth_source_profile=True,
    )
    manifest = build_experiment_manifest(
        planned,
        runtime_declaration=build_formal_runtime_declaration(
            planned,
            bindings,
        ),
    )
    destination = tmp_path / "project-oauth-runtime-bound-manifest.json"

    write_experiment_manifest(manifest, destination)

    loaded = load_experiment_manifest(destination)
    assert loaded == manifest
    wire = json.loads(destination.read_text(encoding="utf-8"))
    assert wire["runtime"]["execution_environment"]["project_oauth_source_profile"] == {
        "contract_id": ("agent-memory-lab-project-oauth-source-runtime-v1"),
        "content_sha256": (
            bindings.execution_environment_runtime.construction_spec.project_oauth_source.profile.content_sha256
        ),
    }
    construction_spec = bindings.execution_environment_runtime.construction_spec
    with pytest.raises(
        ValueError,
        match="declaration project OAuth source profile must match",
    ):
        replace(construction_spec, project_oauth_source=None)


def test_runtime_bound_manifest_round_trips_every_authorized_runtime_pin(
    tmp_path: Path,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
        rich_agent_image=True,
    )
    runtime = build_formal_runtime_declaration(planned, bindings)
    manifest = build_experiment_manifest(planned, runtime_declaration=runtime)
    destination = tmp_path / "runtime-bound-manifest.json"

    write_experiment_manifest(manifest, destination)

    assert load_experiment_manifest(destination) == manifest
    wire = json.loads(destination.read_text(encoding="utf-8"))
    assert wire["schema_version"] == 5
    assert wire["execution_lane_protocol"] == {
        "dispatch_policy": "provider_lanes_fifo",
        "max_concurrent_benchmark_runs": 1,
        "max_concurrent_per_lane": 1,
        "strict_serial_per_provider": True,
        "lanes": [
            {
                "lane_id": "lane:openai:admission-agent",
                "lane_ordinal": 1,
                "coding_agent_id": "admission-agent",
                "provider_id": "openai",
                "ordered_run_ids": [manifest.schedule.runs[0].run_id],
            }
        ],
    }
    assert wire["runtime"]["coding_agents"] == [
        {
            "coding_agent_id": "admission-agent",
            "provider_id": "openai",
            "model_id": "gpt-5.3-codex",
            "model_request_parameters": [
                {"name": "reasoning_effort", "value": "high"},
                {"name": "temperature", "value": 0.0},
            ],
            "image": {
                "reference": "example.invalid/agent-c@sha256:" + "a" * 64,
                "content_id": "sha256:" + "c" * 64,
                "platform": "linux/arm64",
                "python_version": "3.11.9",
                "node_version": "v22.17.0",
                "cli_versions": [
                    {
                        "cli_id": "codex",
                        "executable_path": "/usr/local/bin/codex",
                        "version": "codex-cli 0.144.1",
                    }
                ],
                "dependency_versions": [{"name": "agent-memory-lab", "version": "0.1.0"}],
                "tools": [
                    {
                        "evidence_id": "image-tool:cccccccccccc:memory-tool",
                        "executable": "memory-tool",
                        "version": "1.2.3",
                        "source_revision": "1" * 40,
                        "container_path": "/opt/agent-memory-lab/bin/memory-tool",
                        "content_sha256": "2" * 64,
                    }
                ],
            },
        }
    ]
    assert wire["runtime"]["evaluator"]["configuration_sha256"] == "f" * 64
    assert wire["runtime"]["execution_environment"] == {
        "implementation_id": "docker-declared-gateways",
        "implementation_version": "0.1.0",
        "configuration_sha256": "3" * 64,
        "agent_network_mode": "declared_provider_gateways_only",
        "evaluator_network_mode": "none",
        "model_gateway_contracts": [
            {
                "contract_id": "openai-model-gateway-v1",
                "content_sha256": "4" * 64,
            }
        ],
        "oauth_gateway_contracts": [
            {
                "contract_id": "openai-oauth-gateway-v1",
                "content_sha256": "5" * 64,
            }
        ],
        "gateway_profile_contracts": [
            {
                "contract_id": "openai-declared-gateway-profile-v1",
                "content_sha256": "b" * 64,
            }
        ],
        "attempt_gateway_policy_contracts": [
            {
                "contract_id": "openai-subscription-attempt-policy-v1",
                "content_sha256": "c" * 64,
            }
        ],
        "oauth_bootstrap_gateway_policy_contracts": [
            {
                "contract_id": "openai-oauth-bootstrap-policy-v1",
                "content_sha256": "d" * 64,
            }
        ],
        "credential_materialization_profiles": [
            {
                "contract_id": "official-oauth-tmpfs-v1",
                "content_sha256": "6" * 64,
            }
        ],
        "project_oauth_source_profile": None,
        "mount_profile": {
            "contract_id": "formal-mounts-v1",
            "content_sha256": "7" * 64,
        },
        "hook_relay_profile": {
            "contract_id": HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            "content_sha256": HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        },
        "tool_mediator_profile": {
            "contract_id": HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
            "content_sha256": HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
        },
        "cleanup_profile": {
            "contract_id": "bounded-cleanup-v1",
            "content_sha256": "a" * 64,
        },
    }
    assert wire["runtime"]["mechanisms"] == [
        {"mechanism_id": "declared-setup", "configuration_sha256": "e" * 64}
    ]
    assert wire["runtime"]["variants"][0]["variant_id"] == "declared-setup-variant"
    assert len(wire["runtime"]["variants"][0]["configuration_sha256"]) == 64
    assert wire["runtime"]["tool_mediators"] == []


def test_legacy_schema_v3_runtime_manifest_remains_decodable_but_has_no_lane_authority(
    tmp_path: Path,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    current = build_experiment_manifest(
        planned,
        runtime_declaration=build_formal_runtime_declaration(planned, bindings),
    )
    legacy_path = _write_legacy_runtime_manifest(
        current,
        tmp_path / "legacy-runtime-v3.json",
        schema_version=3,
    )

    legacy = load_experiment_manifest(legacy_path)

    assert legacy.schema_version == 3
    assert legacy.runtime_declaration == current.runtime_declaration
    assert legacy.schedule == current.schedule
    assert legacy.execution_lane_protocol is None


def test_formal_execution_lane_protocol_is_provider_bound_and_preserves_schedule_order(
    tmp_path: Path,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    plan = replace(
        planned.plan,
        coding_agent_ids=("claude-code", "codex"),
        repetitions=2,
    )
    schedule = build_experiment_schedule(plan)
    runtime = build_formal_runtime_declaration(planned, bindings)
    source_agent = runtime.coding_agents[0]
    runtime = replace(
        runtime,
        coding_agents=(
            replace(
                source_agent,
                coding_agent_id="claude-code",
                provider_id="anthropic",
            ),
            replace(
                source_agent,
                coding_agent_id="codex",
                provider_id="openai",
            ),
        ),
        hook_dispatches=(),
        tool_mediators=(),
    )

    protocol = build_formal_execution_lane_protocol(schedule, runtime)

    assert protocol.dispatch_policy is FormalExecutionDispatchPolicy.PROVIDER_LANES_FIFO
    assert protocol.max_concurrent_benchmark_runs == 2
    assert protocol.max_concurrent_per_lane == 1
    assert protocol.strict_serial_per_provider is True
    assert tuple(lane.lane_ordinal for lane in protocol.lanes) == (1, 2)
    assert tuple(
        (lane.lane_id, lane.coding_agent_id, lane.provider_id) for lane in protocol.lanes
    ) == (
        ("lane:anthropic:claude-code", "claude-code", "anthropic"),
        ("lane:openai:codex", "codex", "openai"),
    )
    for lane in protocol.lanes:
        assert lane.ordered_run_ids == tuple(
            run.run_id for run in schedule.runs if run.coding_agent_id == lane.coding_agent_id
        )


def test_formal_execution_lane_protocol_rejects_two_agents_sharing_one_provider(
    tmp_path: Path,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    plan = replace(planned.plan, coding_agent_ids=("claude-code", "codex"))
    schedule = build_experiment_schedule(plan)
    runtime = build_formal_runtime_declaration(planned, bindings)
    source_agent = runtime.coding_agents[0]
    runtime = replace(
        runtime,
        coding_agents=(
            replace(source_agent, coding_agent_id="claude-code"),
            replace(source_agent, coding_agent_id="codex"),
        ),
        hook_dispatches=(),
        tool_mediators=(),
    )

    with pytest.raises(ValueError, match="provider identities must be unique"):
        build_formal_execution_lane_protocol(schedule, runtime)


def test_schema_v6_and_legacy_v4_runtime_manifests_decode_the_exact_evaluator_catalog(
    tmp_path: Path,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    runtime = build_formal_runtime_declaration(planned, bindings)
    assert runtime.evaluator is not None
    catalog_runtime = replace(
        runtime,
        evaluator=None,
        evaluator_catalog=EvaluatorCatalogRuntimeDeclaration(
            catalog_id="long-v1-evaluators-20260725",
            content_sha256="1" * 64,
            evaluator_id="swebench",
            configuration_sha256="2" * 64,
            routes=(
                EvaluatorCatalogRouteRuntimeDeclaration(
                    binding_id="pandas311",
                    scenario_id="featurebench-pandas-large-3",
                    repository_revisions=("3" * 40,),
                    image=runtime.evaluator.image,
                    resources=EvaluatorResourceProfile(
                        memory="4g",
                        tmpfs_size="1g",
                        pids_limit=512,
                    ),
                ),
            ),
        ),
    )
    manifest = build_experiment_manifest(planned, runtime_declaration=catalog_runtime)
    destination = tmp_path / "runtime-bound-manifest-v6.json"

    write_experiment_manifest(manifest, destination)

    assert manifest.schema_version == 6
    assert load_experiment_manifest(destination) == manifest
    wire = json.loads(destination.read_text(encoding="utf-8"))
    assert wire["schema_version"] == 6
    assert wire["runtime"]["evaluator"] is None
    assert wire["runtime"]["evaluator_catalog"] == {
        "catalog_id": "long-v1-evaluators-20260725",
        "configuration_sha256": "2" * 64,
        "content_sha256": "1" * 64,
        "evaluator_id": "swebench",
        "routes": [
            {
                "binding_id": "pandas311",
                "image": wire["runtime"]["evaluator_catalog"]["routes"][0]["image"],
                "repository_revisions": ["3" * 40],
                "resources": {"memory": "4g", "pids_limit": 512, "tmpfs_size": "1g"},
                "scenario_id": "featurebench-pandas-large-3",
            }
        ],
    }
    legacy_path = _write_legacy_runtime_manifest(
        manifest,
        tmp_path / "legacy-runtime-v4.json",
        schema_version=4,
    )
    legacy = load_experiment_manifest(legacy_path)
    assert legacy.schema_version == 4
    assert legacy.runtime_declaration == manifest.runtime_declaration
    assert legacy.schedule == manifest.schedule
    assert legacy.execution_lane_protocol is None


@pytest.mark.parametrize(
    "mutate, message",
    (
        (lambda wire: wire.pop("runtime"), "manifest fields"),
        (lambda wire: wire.update({"unexpected": True}), "manifest fields"),
        (
            lambda wire: wire["runtime"]["coding_agents"][0]["image"].update({"unexpected": True}),
            "runtime image fields",
        ),
        (
            lambda wire: wire["runtime"]["coding_agents"][0].pop("model_id"),
            "coding agent runtime fields",
        ),
        (
            lambda wire: wire["runtime"]["execution_environment"].update({"unexpected": True}),
            "execution environment runtime fields",
        ),
        (
            lambda wire: wire["runtime"]["execution_environment"].pop("cleanup_profile"),
            "execution environment runtime fields",
        ),
        (
            lambda wire: wire["runtime"]["execution_environment"].pop(
                "project_oauth_source_profile"
            ),
            "execution environment runtime fields",
        ),
        (
            lambda wire: wire["runtime"]["execution_environment"].update(
                {"project_credential_source_profile": None}
            ),
            "execution environment runtime fields",
        ),
        (
            lambda wire: wire["runtime"]["execution_environment"]["model_gateway_contracts"][
                0
            ].update({"unexpected": True}),
            "model_gateway_contracts entry fields",
        ),
        (
            lambda wire: wire["runtime"]["execution_environment"][
                "attempt_gateway_policy_contracts"
            ][0].update({"content_sha256": "d" * 64, "unexpected": True}),
            "attempt_gateway_policy_contracts entry fields",
        ),
        (lambda wire: wire.update({"schema_version": 2}), "schema_version must be one of"),
        (lambda wire: wire.pop("execution_lane_protocol"), "manifest fields"),
        (
            lambda wire: wire["execution_lane_protocol"].update({"max_concurrent_per_lane": 2}),
            "max_concurrent_per_lane",
        ),
        (
            lambda wire: wire["execution_lane_protocol"]["lanes"][0].update(
                {"provider_id": "anthropic"}
            ),
            "provider identity",
        ),
        (
            lambda wire: wire["execution_lane_protocol"]["lanes"][0].update(
                {"ordered_run_ids": ["run:unexpected"]}
            ),
            "ordered run ids",
        ),
    ),
)
def test_runtime_manifest_wire_rejects_missing_unknown_and_old_schema(
    tmp_path: Path,
    mutate,
    message: str,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    path = tmp_path / "manifest.json"
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=build_formal_runtime_declaration(planned, bindings),
        ),
        path,
    )
    wire = json.loads(path.read_text(encoding="utf-8"))
    mutate(wire)
    path.write_text(json.dumps(wire), encoding="utf-8")

    with pytest.raises(ExperimentManifestWireError, match=message):
        load_experiment_manifest(path)


def test_runtime_manifest_wire_rejects_duplicate_json_fields(tmp_path: Path) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    path = tmp_path / "manifest.json"
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=build_formal_runtime_declaration(planned, bindings),
        ),
        path,
    )
    encoded = path.read_text(encoding="utf-8")
    path.write_text(
        encoded.replace(
            '"schema_version": 5,',
            '"schema_version": 5, "schema_version": 5,',
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ExperimentManifestWireError, match="duplicate JSON field"):
        load_experiment_manifest(path)


def test_manifest_byte_decoder_rejects_non_utf8_input_as_a_wire_error() -> None:
    with pytest.raises(ExperimentManifestWireError, match="utf-8"):
        decode_experiment_manifest(b"\xff")


def test_manifest_byte_decoder_rejects_malformed_json_as_a_wire_error() -> None:
    with pytest.raises(ExperimentManifestWireError, match="Expecting property name"):
        decode_experiment_manifest(b"{")


def test_runtime_manifest_wire_rejects_duplicate_environment_fields(tmp_path: Path) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    path = tmp_path / "manifest.json"
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=build_formal_runtime_declaration(planned, bindings),
        ),
        path,
    )
    encoded = path.read_text(encoding="utf-8")
    path.write_text(
        encoded.replace(
            '"agent_network_mode": "declared_provider_gateways_only",',
            (
                '"agent_network_mode": "declared_provider_gateways_only", '
                '"agent_network_mode": "declared_provider_gateways_only",'
            ),
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ExperimentManifestWireError, match="duplicate JSON field"):
        load_experiment_manifest(path)


def test_runtime_manifest_wire_rejects_non_finite_environment_values(
    tmp_path: Path,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    path = tmp_path / "manifest.json"
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=build_formal_runtime_declaration(planned, bindings),
        ),
        path,
    )
    wire = json.loads(path.read_text(encoding="utf-8"))
    wire["runtime"]["execution_environment"]["implementation_version"] = float("nan")
    path.write_text(json.dumps(wire), encoding="utf-8")

    with pytest.raises(ExperimentManifestWireError, match="non-finite JSON number"):
        load_experiment_manifest(path)


def test_authorized_runtime_a_cannot_build_an_application_with_runtime_b(
    tmp_path: Path,
) -> None:
    planned, runtime_a = _runtime_bindings(
        tmp_path / "runtime-a",
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    runtime_b = replace(
        runtime_a,
        agents=(
            replace(
                runtime_a.agents[0],
                model_id="gpt-5.4-codex",
            ),
        ),
    )
    artifact_root = tmp_path / "artifacts"

    with pytest.raises(FormalExperimentAdmissionError, match="authorized runtime"):
        admit_and_build_application(
            planned_experiment=planned,
            authorized_runtime_declaration=build_formal_runtime_declaration(
                planned,
                runtime_a,
            ),
            artifact_root=artifact_root,
            runtime_bindings=runtime_b,
        )

    assert not artifact_root.exists()


def test_authorized_agent_image_cannot_be_replaced_by_another_content_id(
    tmp_path: Path,
) -> None:
    planned, runtime_a = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    replacement_image = _trusted_image(
        planned,
        label="replacement-agent",
        image_digest_character="a",
        content_digest_character="7",
    )
    runtime_b = replace(
        runtime_a,
        agents=(replace(runtime_a.agents[0], image=replacement_image),),
        execution_environment_runtime=_ManifestOnlyEnvironmentRuntime(
            construction_spec=replace(
                runtime_a.execution_environment_runtime.construction_spec,
                agent_images=(ExecutionAgentImageBinding("admission-agent", replacement_image),),
            ),
        ),
    )
    artifact_root = tmp_path / "artifacts"

    with pytest.raises(FormalExperimentAdmissionError, match="authorized runtime"):
        admit_and_build_application(
            planned_experiment=planned,
            authorized_runtime_declaration=build_formal_runtime_declaration(
                planned,
                runtime_a,
            ),
            artifact_root=artifact_root,
            runtime_bindings=runtime_b,
        )

    assert not artifact_root.exists()


def test_environment_construction_spec_cannot_hide_an_agent_image_replacement(
    tmp_path: Path,
) -> None:
    planned, runtime = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    replacement_image = _trusted_image(
        planned,
        label="unbound-replacement-agent",
        image_digest_character="a",
        content_digest_character="7",
    )

    with pytest.raises(ValueError, match="construction agent images"):
        replace(
            runtime,
            agents=(replace(runtime.agents[0], image=replacement_image),),
        )


def test_authorized_environment_cannot_be_replaced_by_another_factory_spec(
    tmp_path: Path,
) -> None:
    planned, runtime_a = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    runtime_b = replace(
        runtime_a,
        execution_environment_runtime=_ManifestOnlyEnvironmentRuntime(
            construction_spec=replace(
                runtime_a.execution_environment_runtime.construction_spec,
                declaration=replace(
                    runtime_a.execution_environment_runtime.declaration,
                    cleanup_profile=runtime_contract_pin("bounded-cleanup-v2", "b"),
                ),
            ),
        ),
    )
    artifact_root = tmp_path / "artifacts"

    with pytest.raises(FormalExperimentAdmissionError, match="authorized runtime"):
        admit_and_build_application(
            planned_experiment=planned,
            authorized_runtime_declaration=build_formal_runtime_declaration(
                planned,
                runtime_a,
            ),
            artifact_root=artifact_root,
            runtime_bindings=runtime_b,
        )

    assert not artifact_root.exists()


def test_formal_runtime_bindings_reject_a_bare_environment_callback(
    tmp_path: Path,
) -> None:
    _, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )

    with pytest.raises(ValueError, match="provide construction_spec, declaration, and create"):
        replace(
            bindings,
            execution_environment_runtime=lambda request: None,
        )


@dataclass(frozen=True)
class _SeparatedCallbackEnvironmentRuntime:
    implementation_id: ClassVar[str] = "docker-declared-gateways"
    implementation_version: ClassVar[str] = "0.1.0"
    construction_spec: ExecutionEnvironmentConstructionSpec
    callback: object

    @property
    def declaration(self) -> ExecutionEnvironmentRuntimeDeclaration:
        return self.construction_spec.declaration

    def preflight_before_artifact_creation(self) -> None:
        """Keep this invalid shape focused on its extra callback field."""

    def create(self, request):
        return self.callback(request)


def test_formal_runtime_bindings_reject_separate_callback_metadata(
    tmp_path: Path,
) -> None:
    _, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )

    with pytest.raises(ValueError, match="construction configuration"):
        replace(
            bindings,
            execution_environment_runtime=_SeparatedCallbackEnvironmentRuntime(
                construction_spec=bindings.execution_environment_runtime.construction_spec,
                callback=lambda request: None,
            ),
        )


@dataclass(frozen=True)
class _UndeclaredEnvironmentConfigurationRuntime:
    implementation_id: ClassVar[str] = "docker-declared-gateways"
    implementation_version: ClassVar[str] = "0.1.0"
    construction_spec: ExecutionEnvironmentConstructionSpec
    hidden_network_mode: str

    @property
    def declaration(self) -> ExecutionEnvironmentRuntimeDeclaration:
        return self.construction_spec.declaration

    def preflight_before_artifact_creation(self) -> None:
        """Keep this invalid shape focused on hidden immutable config."""

    def create(self, request):
        del request
        raise AssertionError(self.hidden_network_mode)


def test_formal_runtime_bindings_reject_immutable_configuration_outside_declaration(
    tmp_path: Path,
) -> None:
    _, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )

    with pytest.raises(ValueError, match="construction configuration"):
        replace(
            bindings,
            execution_environment_runtime=_UndeclaredEnvironmentConfigurationRuntime(
                construction_spec=bindings.execution_environment_runtime.construction_spec,
                hidden_network_mode="host",
            ),
        )


def test_formal_runtime_bindings_reject_factory_implementation_identity_drift(
    tmp_path: Path,
) -> None:
    _, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )

    with pytest.raises(ValueError, match="implementation identity"):
        replace(
            bindings,
            execution_environment_runtime=_ManifestOnlyEnvironmentRuntime(
                construction_spec=replace(
                    bindings.execution_environment_runtime.construction_spec,
                    declaration=replace(
                        formal_environment_runtime_declaration(),
                        implementation_id="different-implementation",
                    ),
                ),
            ),
        )


def test_run_command_rejects_loader_runtime_drift_before_creating_artifacts(
    tmp_path: Path,
) -> None:
    planned, runtime_a = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    runtime_b = replace(
        runtime_a,
        execution_environment_runtime=_ManifestOnlyEnvironmentRuntime(
            construction_spec=replace(
                runtime_a.execution_environment_runtime.construction_spec,
                evaluator=replace(
                    runtime_a.execution_environment_runtime.construction_spec.evaluator,
                    configuration_sha256="8" * 64,
                ),
            ),
        ),
    )
    manifest_path = tmp_path / "runtime-bound-manifest.json"
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=build_formal_runtime_declaration(planned, runtime_a),
        ),
        manifest_path,
    )
    artifact_root = tmp_path / "formal-artifacts"
    stdout = io.StringIO()
    stderr = io.StringIO()

    result = main(
        [
            "run",
            "--plan",
            str(tmp_path / "plan.yaml"),
            "--suite",
            str(tmp_path / "suite.yaml"),
            "--scenario-store",
            str(tmp_path / "scenarios"),
            "--experiment-manifest",
            str(manifest_path),
            "--artifact-root",
            str(artifact_root),
            "--authorize-exact-manifest-sha256",
            hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        ],
        stdout=stdout,
        stderr=stderr,
        formal_runtime_loader=lambda _: runtime_b,
    )

    assert result == 2
    assert stdout.getvalue() == ""
    assert "does not exactly match the authorized runtime declaration" in stderr.getvalue()
    assert not artifact_root.exists()


def test_run_command_rejects_not_ready_project_oauth_before_creating_artifacts(
    tmp_path: Path,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
        project_oauth_source_profile=True,
    )
    not_ready_bindings = replace(
        bindings,
        execution_environment_runtime=(
            _NotReadyManifestEnvironmentRuntime(
                construction_spec=(bindings.execution_environment_runtime.construction_spec)
            )
        ),
    )
    manifest_path = tmp_path / "runtime-bound-manifest.json"
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=build_formal_runtime_declaration(
                planned,
                not_ready_bindings,
            ),
        ),
        manifest_path,
    )
    artifact_root = tmp_path / "not-ready-artifacts"
    stdout = io.StringIO()
    stderr = io.StringIO()

    result = main(
        [
            "run",
            "--plan",
            str(tmp_path / "plan.yaml"),
            "--suite",
            str(tmp_path / "suite.yaml"),
            "--scenario-store",
            str(tmp_path / "scenarios"),
            "--experiment-manifest",
            str(manifest_path),
            "--artifact-root",
            str(artifact_root),
            "--authorize-exact-manifest-sha256",
            hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        ],
        stdout=stdout,
        stderr=stderr,
        formal_runtime_loader=lambda _: not_ready_bindings,
    )

    assert result == 2
    assert stdout.getvalue() == ""
    assert "project OAuth source is not READY" in stderr.getvalue()
    assert not artifact_root.exists()


def test_plan_can_write_a_runtime_bound_manifest_without_starting_a_run(
    tmp_path: Path,
) -> None:
    _, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    manifest_path = tmp_path / "runtime-bound-manifest.json"
    artifact_root = tmp_path / "formal-artifacts"
    stdout = io.StringIO()
    stderr = io.StringIO()

    result = main(
        [
            "plan",
            "--plan",
            str(tmp_path / "plan.yaml"),
            "--suite",
            str(tmp_path / "suite.yaml"),
            "--scenario-store",
            str(tmp_path / "scenarios"),
            "--output-manifest",
            str(manifest_path),
        ],
        stdout=stdout,
        stderr=stderr,
        formal_runtime_loader=lambda _: bindings,
    )

    assert result == 0
    assert stderr.getvalue() == ""
    manifest = load_experiment_manifest(manifest_path)
    assert manifest.runtime_declaration is not None
    assert "Formal runtime binding: bound" in stdout.getvalue()
    assert "Formal benchmark execution dispatch: provider_lanes_fifo" in stdout.getvalue()
    assert "Maximum concurrent BenchmarkRuns: 1" in stdout.getvalue()
    assert "Maximum concurrent BenchmarkRuns per lane: 1" in stdout.getvalue()
    assert "Strict serial per provider: yes" in stdout.getvalue()
    assert "Formal benchmark execution lanes:" in stdout.getvalue()
    assert (
        "  1. lane:openai:admission-agent provider=openai agent=admission-agent"
        in stdout.getvalue()
    )
    assert f"     FIFO: {manifest.schedule.runs[0].run_id}" in stdout.getvalue()
    assert "PLAN ONLY: no BenchmarkRun was started" in stdout.getvalue()
    assert not artifact_root.exists()


def test_legacy_runtime_manifest_cannot_authorize_a_new_formal_benchmark_execution(
    tmp_path: Path,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    current = build_experiment_manifest(
        planned,
        runtime_declaration=build_formal_runtime_declaration(planned, bindings),
    )
    legacy_path = _write_legacy_runtime_manifest(
        current,
        tmp_path / "legacy-runtime-v3.json",
        schema_version=3,
    )
    artifact_root = tmp_path / "legacy-formal-artifacts"
    runtime_loads: list[str] = []
    stdout = io.StringIO()
    stderr = io.StringIO()

    result = main(
        [
            "run",
            "--plan",
            str(tmp_path / "plan.yaml"),
            "--suite",
            str(tmp_path / "suite.yaml"),
            "--scenario-store",
            str(tmp_path / "scenarios"),
            "--experiment-manifest",
            str(legacy_path),
            "--artifact-root",
            str(artifact_root),
            "--authorize-exact-manifest-sha256",
            hashlib.sha256(legacy_path.read_bytes()).hexdigest(),
        ],
        stdout=stdout,
        stderr=stderr,
        formal_runtime_loader=lambda value: runtime_loads.append(value.plan.plan_id),
    )

    assert result == 2
    assert stdout.getvalue() == ""
    assert "manifest does not exactly match the frozen plan" in stderr.getvalue()
    assert runtime_loads == []
    assert not artifact_root.exists()


def test_plan_without_manifest_output_does_not_load_formal_runtime(tmp_path: Path) -> None:
    _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    runtime_loads: list[str] = []
    stdout = io.StringIO()
    stderr = io.StringIO()

    result = main(
        [
            "plan",
            "--plan",
            str(tmp_path / "plan.yaml"),
            "--suite",
            str(tmp_path / "suite.yaml"),
            "--scenario-store",
            str(tmp_path / "scenarios"),
        ],
        stdout=stdout,
        stderr=stderr,
        formal_runtime_loader=lambda planned: runtime_loads.append(planned.plan.plan_id),
    )

    assert result == 0
    assert stderr.getvalue() == ""
    assert runtime_loads == []
    assert "Formal runtime binding: unbound (not executable)" in stdout.getvalue()


def test_runtime_changes_produce_different_authorization_hashes(tmp_path: Path) -> None:
    planned, runtime_a = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    runtime_b = replace(
        runtime_a,
        memory_mechanisms=(
            replace(
                runtime_a.memory_mechanisms[0],
                configuration_sha256="9" * 64,
            ),
        ),
    )
    path_a = tmp_path / "runtime-a.json"
    path_b = tmp_path / "runtime-b.json"
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=build_formal_runtime_declaration(planned, runtime_a),
        ),
        path_a,
    )
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=build_formal_runtime_declaration(planned, runtime_b),
        ),
        path_b,
    )

    assert (
        hashlib.sha256(path_a.read_bytes()).hexdigest()
        != hashlib.sha256(path_b.read_bytes()).hexdigest()
    )


@pytest.mark.parametrize(
    "change_environment",
    (
        lambda value: replace(value, configuration_sha256="b" * 64),
        lambda value: replace(value, agent_network_mode=ExecutionNetworkMode.NONE),
        lambda value: replace(
            value,
            evaluator_network_mode=ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY,
        ),
        lambda value: replace(
            value,
            model_gateway_contracts=(runtime_contract_pin("openai-model-gateway-v2", "b"),),
        ),
        lambda value: replace(
            value,
            oauth_gateway_contracts=(runtime_contract_pin("openai-oauth-gateway-v2", "b"),),
        ),
        lambda value: replace(
            value,
            gateway_profile_contracts=(
                runtime_contract_pin("openai-declared-gateway-profile-v2", "b"),
            ),
        ),
        lambda value: replace(
            value,
            attempt_gateway_policy_contracts=(
                runtime_contract_pin("openai-subscription-attempt-policy-v2", "b"),
            ),
        ),
        lambda value: replace(
            value,
            oauth_bootstrap_gateway_policy_contracts=(
                runtime_contract_pin("openai-oauth-bootstrap-policy-v2", "b"),
            ),
        ),
        lambda value: replace(
            value,
            credential_materialization_profiles=(
                runtime_contract_pin("official-oauth-tmpfs-v2", "b"),
            ),
        ),
        lambda value: replace(
            value,
            mount_profile=runtime_contract_pin("formal-mounts-v2", "b"),
        ),
        lambda value: replace(
            value,
            hook_relay_profile=runtime_contract_pin("native-hook-relay-v2", "b"),
        ),
        lambda value: replace(
            value,
            tool_mediator_profile=runtime_contract_pin("tool-mediator-v2", "b"),
        ),
        lambda value: replace(
            value,
            cleanup_profile=runtime_contract_pin("bounded-cleanup-v2", "b"),
        ),
    ),
    ids=(
        "configuration",
        "agent-network",
        "evaluator-network",
        "model-gateway",
        "oauth-gateway",
        "gateway-profile",
        "attempt-gateway-policy",
        "oauth-bootstrap-gateway-policy",
        "credential-materialization",
        "mounts",
        "hook-relay",
        "tool-mediator",
        "cleanup",
    ),
)
def test_every_environment_runtime_change_produces_a_new_authorization_hash(
    tmp_path: Path,
    change_environment,
) -> None:
    planned, runtime_a = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    runtime_b = replace(
        runtime_a,
        execution_environment_runtime=_ManifestOnlyEnvironmentRuntime(
            construction_spec=replace(
                runtime_a.execution_environment_runtime.construction_spec,
                declaration=change_environment(runtime_a.execution_environment_runtime.declaration),
            ),
        ),
    )
    path_a = tmp_path / "environment-a.json"
    path_b = tmp_path / "environment-b.json"
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=build_formal_runtime_declaration(planned, runtime_a),
        ),
        path_a,
    )
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=build_formal_runtime_declaration(planned, runtime_b),
        ),
        path_b,
    )

    assert (
        hashlib.sha256(path_a.read_bytes()).digest() != hashlib.sha256(path_b.read_bytes()).digest()
    )


@pytest.mark.parametrize(
    "change_environment",
    (
        lambda value: replace(value, implementation_id="docker-declared-gateways-v2"),
        lambda value: replace(value, implementation_version="0.2.0"),
    ),
    ids=("implementation", "version"),
)
def test_environment_implementation_identity_changes_manifest_authorization_hash(
    tmp_path: Path,
    change_environment,
) -> None:
    planned, bindings = _runtime_bindings(
        tmp_path,
        model_id="gpt-5.3-codex",
        agent_content_digest_character="c",
    )
    runtime_a = build_formal_runtime_declaration(planned, bindings)
    runtime_b = replace(
        runtime_a,
        execution_environment=change_environment(runtime_a.execution_environment),
    )
    path_a = tmp_path / "implementation-a.json"
    path_b = tmp_path / "implementation-b.json"
    write_experiment_manifest(
        build_experiment_manifest(planned, runtime_declaration=runtime_a),
        path_a,
    )
    write_experiment_manifest(
        build_experiment_manifest(planned, runtime_declaration=runtime_b),
        path_b,
    )

    assert (
        hashlib.sha256(path_a.read_bytes()).digest() != hashlib.sha256(path_b.read_bytes()).digest()
    )


def test_request_parameter_number_types_are_distinct_runtime_bindings() -> None:
    assert ModelRequestParameter("temperature", 0) != ModelRequestParameter("temperature", 0.0)
    assert ModelRequestParameter("temperature", -0.0) != ModelRequestParameter("temperature", 0.0)


@pytest.mark.parametrize(
    "name",
    ("api_key", "provider_client_secret", "refresh_token", "authorization"),
)
def test_model_request_parameters_cannot_carry_credentials(name: str) -> None:
    with pytest.raises(ValueError, match="credential material"):
        ModelRequestParameter(name, "not-a-real-secret")
