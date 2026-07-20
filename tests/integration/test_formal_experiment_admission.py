from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest
import yaml

from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
    ContainerDependencyVersion,
    ContainerImageAdmissionRequest,
    ContainerToolArtifact,
    TrustedContainerImageAdmission,
    _inspect_and_admit_container_image,
)
from agent_memory_lab.execution.tool_mediator import (
    build_authoritative_tool_descriptor,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalAgentRuntime,
    FormalContainerImage,
    FormalExperimentAdmission,
    FormalExperimentAdmissionError,
    FormalExperimentAdmissionRequest,
    FormalMemoryMechanismFactory,
    admit_formal_experiment,
    describe_formal_runtime,
)
from agent_memory_lab.experiment_orchestrator.manifest import (
    ExperimentManifestWireError,
    build_experiment_manifest,
    load_experiment_manifest,
    write_experiment_manifest,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import (
    PlannedExperiment,
    plan_experiment,
)
from agent_memory_lab.implementations.agents.claude_code.renderer import (
    ClaudeCodeAgentSetupRenderer,
)
from agent_memory_lab.interfaces.agent_setup_renderer import AgentSetupRenderer
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession
from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.models.agent import AgentCapability, StartCodingTaskSessionRequest
from agent_memory_lab.models.agent_setup import (
    AgentHook,
    AgentHookBundle,
    AgentHookEvent,
    AgentInstructions,
    LocalHookHandler,
    ResolvedToolArtifact,
    ToolBundle,
)
from agent_memory_lab.models.experiment import RuntimeContractPin
from agent_memory_lab.models.hook_dispatch import (
    HookCadenceEffectEvidence,
    HookEffectPolicy,
)
from agent_memory_lab.models.memory import (
    MemoryAuditPolicy,
    MemorySetupContext,
    MemorySetupPlan,
)
from agent_memory_lab.run_records.recorder import RunRecorder
from tests.support.formal_environment_runtime import (
    formal_environment_runtime_declaration,
)

PINNED_IMAGE = FormalContainerImage(
    reference="example.invalid/agent@sha256:" + "a" * 64,
    content_id="sha256:" + "c" * 64,
    platform="linux/arm64",
)
PINNED_EVALUATOR_IMAGE = FormalContainerImage(
    reference="example.invalid/evaluator@sha256:" + "b" * 64,
    content_id="sha256:" + "d" * 64,
    platform="linux/arm64",
)
TOOL_REVISION = "c" * 40


def _admission_tool_contract() -> tuple[ToolBundle, ResolvedToolArtifact]:
    return (
        ToolBundle(
            contribution_id="admission-tool",
            owner="declared-setup",
            executable="admission-tool",
            version="1.0.0",
            source_revision=TOOL_REVISION,
            allowed_subcommands=(("query",),),
        ),
        ResolvedToolArtifact(
            evidence_id="admission-tool-evidence",
            executable="admission-tool",
            version="1.0.0",
            source_revision=TOOL_REVISION,
            container_path=PurePosixPath("/opt/agent-memory-lab/bin/admission-tool"),
            content_sha256="d" * 64,
        ),
    )


class _TrustedImageRunner:
    def __init__(
        self,
        *,
        image_content_id: str,
        cli_versions: tuple[ContainerCliVersion, ...],
        dependency_versions: tuple[ContainerDependencyVersion, ...],
        tools: tuple[ContainerToolArtifact, ...],
    ) -> None:
        self._image_content_id = image_content_id
        self._report = {
            "schema_version": 1,
            "python_version": "3.11.9",
            "node_version": "v22.17.0",
            "cli_versions": [
                {
                    "cli_id": value.cli_id,
                    "executable_path": str(value.executable_path),
                    "version": value.version,
                }
                for value in cli_versions
            ],
            "dependency_versions": [
                {"name": value.name, "version": value.version} for value in dependency_versions
            ],
            "tools": [
                {
                    "executable": tool.executable,
                    "container_path": str(tool.container_path),
                    "content_sha256": tool.content_sha256,
                    "version": tool.version,
                    "source_revision": tool.source_revision,
                }
                for tool in tools
            ],
        }

    def __call__(
        self,
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        del kwargs
        arguments = command[1:]
        if arguments[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(
                command,
                0,
                f"{self._image_content_id}\tlinux\tarm64\n",
                "",
            )
        if arguments and arguments[0] == "create":
            return subprocess.CompletedProcess(command, 0, "e" * 64 + "\n", "")
        if arguments[:2] == ["start", "--attach"]:
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(self._report, sort_keys=True) + "\n",
                "",
            )
        if arguments[:2] == ["rm", "--force"]:
            return subprocess.CompletedProcess(command, 0, "e" * 64 + "\n", "")
        if arguments and arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(command)


def _trusted_image(
    planned: PlannedExperiment,
    *,
    label: str,
    image_digest_character: str,
    content_digest_character: str,
    artifacts: tuple[ResolvedToolArtifact, ...] = (),
    cli_versions: tuple[ContainerCliVersion, ...] = (),
    dependency_versions: tuple[ContainerDependencyVersion, ...] = (),
) -> TrustedContainerImageAdmission:
    tools = tuple(
        ContainerToolArtifact(
            executable=artifact.executable,
            container_path=artifact.container_path,
            content_sha256=artifact.content_sha256,
            version=artifact.version,
            source_revision=artifact.source_revision,
        )
        for artifact in artifacts
    )
    image_reference = f"example.invalid/{label}@sha256:" + image_digest_character * 64
    image_content_id = "sha256:" + content_digest_character * 64
    request = ContainerImageAdmissionRequest(
        image_reference=image_reference,
        expected_platform="linux/arm64",
        expected_python_version="3.11.9",
        expected_node_version="v22.17.0",
        expected_cli_versions=cli_versions,
        expected_dependency_versions=dependency_versions,
        expected_tools=tools,
    )
    root = planned.expanded_suite.repository_scenarios[0].bundle_root.parents[1]
    return _inspect_and_admit_container_image(
        request,
        docker_client_root=root / "trusted-images" / label,
        command_runner=_TrustedImageRunner(
            image_content_id=image_content_id,
            cli_versions=cli_versions,
            dependency_versions=dependency_versions,
            tools=tools,
        ),
        container_identity_factory=lambda: (
            f"formal-admission-{label}",
            f"formal-admission-{label}",
        ),
    )


class AdmissionAgent(CodingAgent):
    def __init__(
        self,
        capabilities: frozenset[AgentCapability] = frozenset(),
        setup_renderer: AgentSetupRenderer | None = None,
    ) -> None:
        self._capabilities = capabilities
        self._setup_renderer = setup_renderer

    @property
    def capabilities(self) -> frozenset[AgentCapability]:
        return self._capabilities

    @property
    def setup_renderer(self) -> AgentSetupRenderer | None:
        return self._setup_renderer

    def start_coding_task_session(
        self,
        request: StartCodingTaskSessionRequest,
    ) -> CodingTaskSession:
        del request
        raise AssertionError("formal admission must not start a CodingTaskSession")


class DeclaredSetupMechanism(MemoryMechanism):
    mechanism_id = "declared-setup"

    def __init__(
        self,
        *,
        required_capabilities: frozenset[AgentCapability] = frozenset(),
        contributions: tuple[object, ...] = (),
    ) -> None:
        self._required_capabilities = required_capabilities
        self._contributions = contributions

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=self._contributions,
            state_scopes=(),
            required_agent_capabilities=self._required_capabilities,
            audit_policy=MemoryAuditPolicy.NO_EXTERNAL_STATE,
        )


def _scenario_content_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _write_planning_inputs(
    tmp_path: Path,
    *,
    max_replacement_blocks: int = 0,
    repetitions: int = 1,
) -> PlannedExperiment:
    scenario_root = tmp_path / "scenarios/minimal-sequence"
    repository = scenario_root / "public/repository"
    tasks = scenario_root / "public/coding_tasks"
    guards = scenario_root / "public/visible_guards"
    hidden_guards = scenario_root / "private/hidden_tests"
    for directory in (repository, tasks, guards, hidden_guards):
        directory.mkdir(parents=True)
    (repository / "product.py").write_text("answer = 42\n", encoding="utf-8")
    (tasks / "task.md").write_text("Preserve answer.\n", encoding="utf-8")
    visible_guard = guards / "test_product.py"
    visible_guard.write_text("def test_product():\n    assert True\n", encoding="utf-8")
    hidden_guard = hidden_guards / "test_private.py"
    hidden_guard.write_text("def test_private():\n    assert True\n", encoding="utf-8")
    scenario_manifest = {
        "schema_version": 1,
        "scenario_id": "minimal-sequence",
        "version": "1",
        "source_revision": "0123456789abcdef",
        "repository_source_path": "public/repository",
        "code_state_policy": "reset",
        "coding_tasks": [
            {
                "coding_task_id": "preserve-answer",
                "position": 1,
                "specification_path": "public/coding_tasks/task.md",
            }
        ],
        "authoritative_guards": [
            {
                "guard_id": "visible-product",
                "visibility": "visible",
                "source_path": "public/visible_guards/test_product.py",
                "content_sha256": hashlib.sha256(visible_guard.read_bytes()).hexdigest(),
                "evaluator_mount_path": "/authoritative/visible/test_product.py",
                "selector": "test_product.py::test_product",
                "role": "regression",
                "flaky_policy": "stable",
                "expected_phase": "all_snapshots",
            },
            {
                "guard_id": "hidden-product",
                "visibility": "hidden",
                "source_path": "private/hidden_tests/test_private.py",
                "content_sha256": hashlib.sha256(hidden_guard.read_bytes()).hexdigest(),
                "evaluator_mount_path": "/authoritative/hidden/test_private.py",
                "selector": "test_private.py::test_private",
                "role": "target",
                "flaky_policy": "stable",
                "expected_phase": "attempt",
            },
        ],
    }
    (scenario_root / "scenario.yaml").write_text(
        yaml.safe_dump(scenario_manifest, sort_keys=False),
        encoding="utf-8",
    )
    suite_manifest = {
        "schema_version": 1,
        "benchmark_id": "coding_agent_memory_continuity",
        "suite_id": "core-v1",
        "version": "1.0.0",
        "scoring_protocol_id": "ordered-progress-v1",
        "feedback_policy": "sanitized_failure_feedback",
        "attempt_policy": {
            "max_attempts_per_coding_task": 10,
            "agent_phase_timeout_seconds": 7200,
        },
        "phase_deadline_policy": {
            "agent_phase_close_timeout_seconds": 120,
            "memory_setup_timeout_seconds": 600,
            "evaluation_invocation_timeout_seconds": 300,
            "evaluation_phase_timeout_seconds": 700,
            "evaluation_overhead_margin_seconds": 100,
            "finalization_timeout_seconds": 120,
            "memory_cleanup_timeout_seconds": 120,
            "environment_close_timeout_seconds": 60,
        },
        "repository_scenarios": [
            {
                "scenario_id": "minimal-sequence",
                "content_sha256": _scenario_content_hash(scenario_root),
            }
        ],
    }
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(yaml.safe_dump(suite_manifest, sort_keys=False), encoding="utf-8")
    plan_manifest = {
        "schema_version": 1,
        "plan_id": "formal-admission-contract",
        "suite_id": "core-v1",
        "suite_version": "1.0.0",
        "suite_content_sha256": hashlib.sha256(suite_path.read_bytes()).hexdigest(),
        "scenario_ids": ["minimal-sequence"],
        "coding_agent_ids": ["admission-agent"],
        "variants": [
            {
                "variant_id": "declared-setup-variant",
                "mechanism_id": "declared-setup",
                "role": "production",
            }
        ],
        "repetitions": repetitions,
        "scheduling_policy": "sequential_diagnostic",
        "randomization_seed": 731,
        "max_replacement_blocks": max_replacement_blocks,
    }
    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text(yaml.safe_dump(plan_manifest, sort_keys=False), encoding="utf-8")
    return plan_experiment(
        plan_manifest_path=plan_path,
        suite_manifest_path=suite_path,
        scenario_store=tmp_path / "scenarios",
    )


def _request(
    planned: PlannedExperiment,
    *,
    agent: CodingAgent | None = None,
    provider_id: str = "test-provider",
    mechanism_factory=None,
    agent_image: TrustedContainerImageAdmission | FormalContainerImage | None = None,
    evaluator_image: TrustedContainerImageAdmission | FormalContainerImage | None = None,
    verified_tool_artifacts: tuple[ResolvedToolArtifact, ...] = (),
) -> FormalExperimentAdmissionRequest:
    resolved_agent_image = agent_image or _trusted_image(
        planned,
        label="agent",
        image_digest_character="a",
        content_digest_character="c",
        artifacts=verified_tool_artifacts,
    )
    resolved_evaluator_image = evaluator_image or _trusted_image(
        planned,
        label="evaluator",
        image_digest_character="b",
        content_digest_character="d",
    )
    return FormalExperimentAdmissionRequest(
        planned_experiment=planned,
        agents=(
            FormalAgentRuntime(
                coding_agent_id="admission-agent",
                provider_id=provider_id,
                model_id="test-model",
                model_request_parameters=(),
                agent=agent or AdmissionAgent(),
                image=resolved_agent_image,
            ),
        ),
        memory_mechanisms=(
            FormalMemoryMechanismFactory(
                mechanism_id="declared-setup",
                configuration_sha256="e" * 64,
                create=mechanism_factory or DeclaredSetupMechanism,
            ),
        ),
        evaluator_id="pytest-evaluator",
        evaluator_configuration_sha256="f" * 64,
        evaluator_image=resolved_evaluator_image,
        execution_environment=formal_environment_runtime_declaration(),
    )


def _assert_no_run_records(recorder: RunRecorder) -> None:
    assert recorder.reached_positions == ()
    assert recorder.envelopes == ()
    assert (recorder.root / "records.jsonl").read_bytes() == b""


def test_plan_wide_admission_returns_one_opaque_gate_before_execution(tmp_path: Path) -> None:
    planned = _write_planning_inputs(tmp_path)

    admission = admit_formal_experiment(_request(planned))

    assert isinstance(admission, FormalExperimentAdmission)
    assert admission.planned_experiment is planned


def test_formal_agent_runtime_rejects_a_constructible_image_descriptor() -> None:
    with pytest.raises(ValueError, match="TrustedContainerImageAdmission"):
        FormalAgentRuntime(
            coding_agent_id="admission-agent",
            provider_id="test-provider",
            model_id="test-model",
            model_request_parameters=(),
            agent=AdmissionAgent(),
            image=PINNED_IMAGE,
        )


def test_formal_agent_runtime_rejects_separately_injected_tool_evidence(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path)
    trusted = _trusted_image(
        planned,
        label="agent",
        image_digest_character="a",
        content_digest_character="c",
    )
    artifact = ResolvedToolArtifact(
        evidence_id="separately-injected-evidence",
        executable="admission-tool",
        version="1.0.0",
        source_revision=TOOL_REVISION,
        container_path=PurePosixPath("/opt/agent-memory-lab/bin/admission-tool"),
        content_sha256="d" * 64,
    )

    with pytest.raises(TypeError, match="verified_tool_artifacts"):
        FormalAgentRuntime(
            coding_agent_id="admission-agent",
            provider_id="test-provider",
            model_id="test-model",
            model_request_parameters=(),
            agent=AdmissionAgent(),
            image=trusted,
            verified_tool_artifacts=(artifact,),  # type: ignore[call-arg]
        )


def test_admission_gate_cannot_be_forged_without_plan_wide_validation(tmp_path: Path) -> None:
    planned = _write_planning_inputs(tmp_path)
    request = _request(planned)

    with pytest.raises(TypeError, match="admit_formal_experiment"):
        FormalExperimentAdmission(
            planned_experiment=planned,
            agents=request.agents,
            memory_mechanisms=request.memory_mechanisms,
            evaluator_image=request.evaluator_image,
            runtime_declaration=describe_formal_runtime(
                planned,
                agents=request.agents,
                memory_mechanisms=request.memory_mechanisms,
                evaluator_id=request.evaluator_id,
                evaluator_configuration_sha256=(request.evaluator_configuration_sha256),
                evaluator_image=request.evaluator_image,
                execution_environment=request.execution_environment,
            ),
        )


def test_admission_gate_rejects_inputs_replaced_after_validation(tmp_path: Path) -> None:
    planned = _write_planning_inputs(tmp_path)
    admission = admit_formal_experiment(_request(planned))
    replacement_evaluator = _trusted_image(
        planned,
        label="replacement-evaluator",
        image_digest_character="f",
        content_digest_character="f",
    )

    with pytest.raises(TypeError, match="admit_formal_experiment"):
        replace(admission, evaluator_image=replacement_evaluator)


def test_replacement_allowance_fails_closed_before_any_run_record(tmp_path: Path) -> None:
    planned = _write_planning_inputs(tmp_path, max_replacement_blocks=1)
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(FormalExperimentAdmissionError, match="replacement"):
        admit_formal_experiment(_request(planned))

    _assert_no_run_records(recorder)


def test_missing_agent_capability_fails_before_any_position_or_record(tmp_path: Path) -> None:
    planned = _write_planning_inputs(tmp_path)
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(FormalExperimentAdmissionError, match="capabilit"):
        admit_formal_experiment(
            _request(
                planned,
                mechanism_factory=lambda: DeclaredSetupMechanism(
                    required_capabilities=frozenset({AgentCapability.HOOKS})
                ),
            )
        )

    _assert_no_run_records(recorder)


def test_claimed_setup_capability_without_renderer_fails_before_any_record(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path)
    recorder = RunRecorder(tmp_path / "records")
    instructions = AgentInstructions(
        contribution_id="admission-instructions",
        owner="declared-setup",
        managed_block_id="admission-workflow",
        content="Use the declared workflow.",
    )

    with pytest.raises(FormalExperimentAdmissionError, match="renderer"):
        admit_formal_experiment(
            _request(
                planned,
                agent=AdmissionAgent(frozenset({AgentCapability.INSTRUCTIONS})),
                mechanism_factory=lambda: DeclaredSetupMechanism(
                    required_capabilities=frozenset({AgentCapability.INSTRUCTIONS}),
                    contributions=(instructions,),
                ),
            )
        )

    _assert_no_run_records(recorder)


def _read_only_hook_bundle() -> AgentHookBundle:
    return AgentHookBundle(
        contribution_id="admission-hooks",
        owner="declared-setup",
        hooks=(
            AgentHook(
                hook_id="pre-flight",
                event=AgentHookEvent.SESSION_START,
                handler=LocalHookHandler(
                    relative_path=PurePosixPath(".memory/hooks/pre-flight.sh"),
                    content=b"#!/bin/sh\nexit 0\n",
                    timeout_seconds=30,
                    effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
                ),
            ),
        ),
    )


def test_formal_hook_admission_rejects_missing_cadence_effect_evidence(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path)
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(FormalExperimentAdmissionError, match="cadence/effect evidence"):
        admit_formal_experiment(
            _request(
                planned,
                provider_id="claude-code",
                agent=AdmissionAgent(
                    frozenset({AgentCapability.HOOKS}),
                    ClaudeCodeAgentSetupRenderer(),
                ),
                mechanism_factory=lambda: DeclaredSetupMechanism(
                    required_capabilities=frozenset({AgentCapability.HOOKS}),
                    contributions=(_read_only_hook_bundle(),),
                ),
            )
        )

    _assert_no_run_records(recorder)


def test_formal_hook_admission_requires_exact_harness_relay_profile(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path)
    recorder = RunRecorder(tmp_path / "records")
    evidence = HookCadenceEffectEvidence(
        evidence_id="claude-code-hook-cadence-effect",
        provider_id="claude-code",
        native_hook_contract_version="claude-code-2.1.185-hooks",
        content_sha256="a" * 64,
    )
    request = _request(
        planned,
        provider_id="claude-code",
        agent=AdmissionAgent(
            frozenset({AgentCapability.HOOKS}),
            ClaudeCodeAgentSetupRenderer(cadence_effect_evidence=evidence),
        ),
        mechanism_factory=lambda: DeclaredSetupMechanism(
            required_capabilities=frozenset({AgentCapability.HOOKS}),
            contributions=(_read_only_hook_bundle(),),
        ),
    )
    request = replace(
        request,
        execution_environment=replace(
            request.execution_environment,
            hook_relay_profile=RuntimeContractPin(
                contract_id="wrong-hook-relay",
                content_sha256="b" * 64,
            ),
        ),
    )

    with pytest.raises(FormalExperimentAdmissionError, match="hook dispatch relay"):
        admit_formal_experiment(request)

    _assert_no_run_records(recorder)


def test_formal_hook_admission_binds_resolved_dispatch_and_evidence_into_manifest(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path)
    evidence = HookCadenceEffectEvidence(
        evidence_id="claude-code-hook-cadence-effect",
        provider_id="claude-code",
        native_hook_contract_version="claude-code-2.1.185-hooks",
        content_sha256="a" * 64,
    )

    admission = admit_formal_experiment(
        _request(
            planned,
            provider_id="claude-code",
            agent=AdmissionAgent(
                frozenset({AgentCapability.HOOKS}),
                ClaudeCodeAgentSetupRenderer(cadence_effect_evidence=evidence),
            ),
            mechanism_factory=lambda: DeclaredSetupMechanism(
                required_capabilities=frozenset({AgentCapability.HOOKS}),
                contributions=(_read_only_hook_bundle(),),
            ),
        )
    )

    (declaration,) = admission.runtime_declaration.hook_dispatches
    assert declaration.run_id == planned.schedule.runs[0].run_id
    assert declaration.coding_task_id == "preserve-answer"
    assert declaration.coding_agent_id == "admission-agent"
    assert declaration.mechanism_id == "declared-setup"
    assert declaration.contribution_id == "admission-hooks"
    assert declaration.resolved_hook.hook_id == "pre-flight"
    assert declaration.resolved_hook.native_event == "SessionStart"
    assert declaration.resolved_hook.dispatch_policy.cadence_effect_evidence == evidence

    manifest = build_experiment_manifest(
        planned,
        runtime_declaration=admission.runtime_declaration,
    )
    destination = tmp_path / "formal-hook-manifest.json"
    write_experiment_manifest(manifest, destination)

    assert load_experiment_manifest(destination) == manifest
    wire = json.loads(destination.read_text(encoding="utf-8"))
    assert wire["runtime"]["hook_dispatches"] == [
        {
            "coding_agent_id": "admission-agent",
            "coding_task_id": "preserve-answer",
            "contribution_id": "admission-hooks",
            "mechanism_id": "declared-setup",
            "resolved_hook": {
                "dispatch_policy": {
                    "cadence_effect_evidence": {
                        "content_sha256": "a" * 64,
                        "evidence_id": "claude-code-hook-cadence-effect",
                        "native_hook_contract_version": "claude-code-2.1.185-hooks",
                        "provider_id": "claude-code",
                    },
                    "deduplication_policy": "same_dispatch_id_transport_retry_only",
                    "effect_policy": "context_only_read_only",
                    "identity_source": "harness_dispatch_id",
                    "native_hook_contract_version": "claude-code-2.1.185-hooks",
                    "provider_exactly_once_claimed": False,
                    "provider_id": "claude-code",
                },
                "handler_content_sha256": hashlib.sha256(b"#!/bin/sh\nexit 0\n").hexdigest(),
                "handler_execution_policy": "local_only",
                "handler_path": ".memory/hooks/pre-flight.sh",
                "hook_id": "pre-flight",
                "native_event": "SessionStart",
                "native_matcher": None,
                "relay_command": [
                    "/opt/agent-memory-lab/bin/hook-dispatch-relay",
                    "--provider-id",
                    "claude-code",
                    "--contribution-id",
                    "admission-hooks",
                    "--hook-id",
                    "pre-flight",
                ],
                "timeout_seconds": 30,
            },
            "run_id": planned.schedule.runs[0].run_id,
        }
    ]

    wrong_task_runtime = replace(
        admission.runtime_declaration,
        hook_dispatches=(replace(declaration, coding_task_id="not-a-scenario-task"),),
    )
    with pytest.raises(ValueError, match="hook dispatch coding_task_id"):
        build_experiment_manifest(
            planned,
            runtime_declaration=wrong_task_runtime,
        )

    policy_wire = wire["runtime"]["hook_dispatches"][0]["resolved_hook"]["dispatch_policy"]
    policy_wire["unexpected"] = True
    destination.write_text(json.dumps(wire), encoding="utf-8")
    with pytest.raises(ExperimentManifestWireError, match="hook dispatch policy fields"):
        load_experiment_manifest(destination)


def test_formal_hook_admission_rejects_renderer_provider_identity_mismatch(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path)
    evidence = HookCadenceEffectEvidence(
        evidence_id="claude-code-hook-cadence-effect",
        provider_id="claude-code",
        native_hook_contract_version="claude-code-2.1.185-hooks",
        content_sha256="a" * 64,
    )

    with pytest.raises(FormalExperimentAdmissionError, match="hook provider identity"):
        admit_formal_experiment(
            _request(
                planned,
                provider_id="different-provider",
                agent=AdmissionAgent(
                    frozenset({AgentCapability.HOOKS}),
                    ClaudeCodeAgentSetupRenderer(cadence_effect_evidence=evidence),
                ),
                mechanism_factory=lambda: DeclaredSetupMechanism(
                    required_capabilities=frozenset({AgentCapability.HOOKS}),
                    contributions=(_read_only_hook_bundle(),),
                ),
            )
        )


def test_later_scheduled_run_failure_still_prevents_every_position_and_record(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path, repetitions=2)
    recorder = RunRecorder(tmp_path / "records")
    factory_call_count = 0

    def create_mechanism() -> DeclaredSetupMechanism:
        nonlocal factory_call_count
        factory_call_count += 1
        if factory_call_count == 1:
            return DeclaredSetupMechanism()
        return DeclaredSetupMechanism(required_capabilities=frozenset({AgentCapability.HOOKS}))

    with pytest.raises(FormalExperimentAdmissionError, match="capabilit"):
        admit_formal_experiment(
            _request(
                planned,
                mechanism_factory=create_mechanism,
            )
        )

    assert factory_call_count == 2
    _assert_no_run_records(recorder)


def test_missing_exact_tool_artifact_fails_before_any_position_or_record(tmp_path: Path) -> None:
    planned = _write_planning_inputs(tmp_path)
    recorder = RunRecorder(tmp_path / "records")
    tool = ToolBundle(
        contribution_id="admission-tool",
        owner="declared-setup",
        executable="admission-tool",
        version="1.0.0",
        source_revision=TOOL_REVISION,
        allowed_subcommands=(("query",),),
    )

    with pytest.raises(FormalExperimentAdmissionError, match="ToolBundle"):
        admit_formal_experiment(
            _request(
                planned,
                agent=AdmissionAgent(frozenset({AgentCapability.TOOLS})),
                mechanism_factory=lambda: DeclaredSetupMechanism(
                    required_capabilities=frozenset({AgentCapability.TOOLS}),
                    contributions=(tool,),
                ),
            )
        )

    _assert_no_run_records(recorder)


def test_guard_hash_drift_fails_before_any_position_or_record(tmp_path: Path) -> None:
    planned = _write_planning_inputs(tmp_path)
    recorder = RunRecorder(tmp_path / "records")
    guard = tmp_path / "scenarios/minimal-sequence/public/visible_guards/test_product.py"
    guard.write_text("def test_product():\n    assert False\n", encoding="utf-8")

    with pytest.raises(FormalExperimentAdmissionError, match="guard.*hash"):
        admit_formal_experiment(_request(planned))

    _assert_no_run_records(recorder)


def test_scenario_content_drift_fails_before_any_position_or_record(tmp_path: Path) -> None:
    planned = _write_planning_inputs(tmp_path)
    recorder = RunRecorder(tmp_path / "records")
    specification = tmp_path / "scenarios/minimal-sequence/public/coding_tasks/task.md"
    specification.write_text("Changed after planning.\n", encoding="utf-8")

    with pytest.raises(FormalExperimentAdmissionError, match="scenario.*content"):
        admit_formal_experiment(_request(planned))

    _assert_no_run_records(recorder)


def test_constructible_evaluator_image_cannot_enter_formal_admission(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path)
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(ValueError, match="TrustedContainerImageAdmission"):
        _request(
            planned,
            evaluator_image=PINNED_EVALUATOR_IMAGE,
        )

    _assert_no_run_records(recorder)


def test_trusted_image_token_rejects_identity_mismatch_after_inspection(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path)
    trusted = _trusted_image(
        planned,
        label="agent",
        image_digest_character="a",
        content_digest_character="c",
    )

    with pytest.raises(TypeError, match="inspect_and_admit_container_image"):
        replace(trusted, platform="linux/amd64")


def test_exact_tool_artifact_can_be_admitted_for_the_pinned_agent_image(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path)
    tool, artifact = _admission_tool_contract()

    admission = admit_formal_experiment(
        _request(
            planned,
            agent=AdmissionAgent(frozenset({AgentCapability.TOOLS})),
            mechanism_factory=lambda: DeclaredSetupMechanism(
                required_capabilities=frozenset({AgentCapability.TOOLS}),
                contributions=(tool,),
            ),
            verified_tool_artifacts=(artifact,),
        )
    )

    assert isinstance(admission, FormalExperimentAdmission)
    assert (
        admission.agents[0].verified_tool_artifacts
        is admission.agents[0].image.verified_tool_artifacts
    )
    assert len(admission.runtime_declaration.tool_mediators) == 1
    mediator = admission.runtime_declaration.tool_mediators[0]
    assert mediator.coding_agent_id == "admission-agent"
    assert mediator.mechanism_id == "declared-setup"
    assert mediator.run_id == planned.schedule.runs[0].run_id
    assert mediator.coding_task_id == (
        planned.expanded_suite.repository_scenarios[0].coding_tasks[0].coding_task_id
    )
    assert mediator.descriptor.contribution_id == "admission-tool"
    assert mediator.descriptor.artifact_path == artifact.container_path
    assert mediator.descriptor.artifact_content_sha256 == artifact.content_sha256
    assert mediator.descriptor.allowed_argv_prefixes == (("admission-tool", "query"),)

    manifest_path = tmp_path / "tool-runtime-manifest.json"
    write_experiment_manifest(
        build_experiment_manifest(
            planned,
            runtime_declaration=admission.runtime_declaration,
        ),
        manifest_path,
    )
    loaded = load_experiment_manifest(manifest_path)
    assert loaded.runtime_declaration == admission.runtime_declaration
    wire = json.loads(manifest_path.read_text(encoding="utf-8"))
    descriptor_wire = wire["runtime"]["tool_mediators"][0]["descriptor"]
    assert descriptor_wire["mediator_implementation_id"] == ("agent-memory-lab-tool-mediator")
    assert descriptor_wire["mediator_implementation_version"] == "1"
    assert len(descriptor_wire["mediator_configuration_sha256"]) == 64
    assert descriptor_wire["artifact"]["container_path"] == str(artifact.container_path)
    assert descriptor_wire["artifact"]["content_sha256"] == artifact.content_sha256
    assert descriptor_wire["allowed_argv_prefixes"] == [["admission-tool", "query"]]
    assert descriptor_wire["denial_policy"] == "exact_argv_prefix_fail_closed"

    descriptor_wire["allowed_argv_prefixes"] = [["admission-tool", "doctor"]]
    manifest_path.write_text(json.dumps(wire), encoding="utf-8")
    with pytest.raises(ExperimentManifestWireError, match="configuration_sha256"):
        load_experiment_manifest(manifest_path)

    wrong_task_runtime = replace(
        admission.runtime_declaration,
        tool_mediators=(replace(mediator, coding_task_id="not-a-scenario-task"),),
    )
    with pytest.raises(ValueError, match="coding_task_id"):
        build_experiment_manifest(planned, runtime_declaration=wrong_task_runtime)

    foreign_artifact = build_authoritative_tool_descriptor(
        contribution_id=tool.contribution_id,
        public_executable=tool.executable,
        artifact_evidence_id="foreign-image-tool",
        artifact_version=tool.version,
        artifact_source_revision=tool.source_revision,
        artifact_path=PurePosixPath("/foreign/image/admission-tool"),
        artifact_content_sha256="e" * 64,
        allowed_subcommands=tool.allowed_subcommands,
    )
    foreign_artifact_runtime = replace(
        admission.runtime_declaration,
        tool_mediators=(replace(mediator, descriptor=foreign_artifact),),
    )
    with pytest.raises(ValueError, match="artifact must belong"):
        build_experiment_manifest(
            planned,
            runtime_declaration=foreign_artifact_runtime,
        )


def test_tool_bundle_rejects_a_non_harness_mediator_profile_before_records(
    tmp_path: Path,
) -> None:
    planned = _write_planning_inputs(tmp_path)
    recorder = RunRecorder(tmp_path / "records")
    tool, artifact = _admission_tool_contract()
    request = _request(
        planned,
        agent=AdmissionAgent(frozenset({AgentCapability.TOOLS})),
        mechanism_factory=lambda: DeclaredSetupMechanism(
            required_capabilities=frozenset({AgentCapability.TOOLS}),
            contributions=(tool,),
        ),
        verified_tool_artifacts=(artifact,),
    )
    request = replace(
        request,
        execution_environment=replace(
            request.execution_environment,
            tool_mediator_profile=RuntimeContractPin(
                contract_id="caller-claimed-tool-mediator",
                content_sha256="9" * 64,
            ),
        ),
    )

    with pytest.raises(
        FormalExperimentAdmissionError,
        match="exact harness-owned tool mediator",
    ):
        admit_formal_experiment(request)

    _assert_no_run_records(recorder)
