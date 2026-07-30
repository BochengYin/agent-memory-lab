from __future__ import annotations

import hashlib
import io
import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli import production_runtime
from agent_memory_lab.cli.main import main
from agent_memory_lab.cli.production_runtime import (
    DEFAULT_LONG_V1_EVALUATOR_CATALOG_PATH,
    DEFAULT_LONG_V1_EVALUATOR_IMAGE_BUILD_LOCK_PATH,
    DEFAULT_PRODUCTION_RUNTIME_LOCK_PATH,
    ProductionRuntimeGate,
    ProductionRuntimeGateError,
    load_production_formal_runtime,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerImageAdmissionRequest,
    _inspect_and_admit_container_image,
)
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.execution.provider_hook_live_evidence import (
    parse_provider_hook_live_result,
)
from agent_memory_lab.execution.tool_mediator import (
    HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
    HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import plan_experiment
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
    project_oauth_source_runtime_configuration_payload,
)
from tests.feasibility.test_claude_ready_reuse_live_evidence import (
    _bound_evidence as passing_claude_ready_evidence,
)
from tests.feasibility.test_codex_ready_reuse_live_evidence import (
    _bound_evidence as passing_codex_ready_evidence,
)
from tests.feasibility.test_provider_native_hook_live_runner import _drivers
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_live_evidence import (  # noqa: E501
    serialize_claude_ready_reuse_live_result,
)
from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_live_evidence import (  # noqa: E501
    serialize_codex_ready_reuse_live_result,
)
from tools.feasibility_checks.container_execution_hook_init_only import live_runner
from tools.production_runtime_lock.oauth_binding import (
    build_current_oauth_feasibility_runtime_binding,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PLAN_MANIFEST = REPOSITORY_ROOT / "experiment_plans" / "core-v1" / "batch-1-preflight-proposal.yaml"
CLAUDE_FORENSIC_PLAN_MANIFEST = (
    REPOSITORY_ROOT / "experiment_plans" / "core-v1" / "claude-d79-forensic-rerun-v1.yaml"
)
LONG_V1_PLAN_MANIFEST = (
    REPOSITORY_ROOT / "experiment_plans" / "long-v1" / "batch-1-preflight-proposal.yaml"
)
SUITE_MANIFEST = (
    REPOSITORY_ROOT
    / "benchmarks"
    / "coding_agent_memory_continuity"
    / "suites"
    / "core-v1"
    / "suite.yaml"
)
LONG_V1_SUITE_MANIFEST = (
    REPOSITORY_ROOT
    / "benchmarks"
    / "coding_agent_memory_continuity"
    / "suites"
    / "long-v1"
    / "suite.yaml"
)
SCENARIO_STORE = (
    REPOSITORY_ROOT / "benchmarks" / "coding_agent_memory_continuity" / "repository_scenarios"
)


def _planned_experiment():
    return plan_experiment(
        plan_manifest_path=PLAN_MANIFEST,
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )


def _planned_claude_forensic_experiment():
    return plan_experiment(
        plan_manifest_path=CLAUDE_FORENSIC_PLAN_MANIFEST,
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )


def _planned_long_v1_experiment():
    return plan_experiment(
        plan_manifest_path=LONG_V1_PLAN_MANIFEST,
        suite_manifest_path=LONG_V1_SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )


def test_production_loader_rejects_an_unapproved_plan_before_reading_runtime_lock(
    tmp_path: Path,
) -> None:
    planned = _planned_experiment()
    unsupported = replace(
        planned,
        plan=replace(planned.plan, plan_id="unapproved-plan"),
    )
    missing_lock = tmp_path / "must-not-be-read.json"

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(
            unsupported,
            runtime_lock_path=missing_lock,
        )

    assert raised.value.gate is ProductionRuntimeGate.UNSUPPORTED_PLAN
    assert raised.value.missing_evidence_ids == ()


def test_production_loader_rejects_a_near_miss_forensic_plan_before_reading_runtime_lock(
    tmp_path: Path,
) -> None:
    planned = _planned_claude_forensic_experiment()
    unsupported = replace(
        planned,
        plan=replace(planned.plan, randomization_seed=80),
    )
    missing_lock = tmp_path / "must-not-be-read.json"

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(
            unsupported,
            runtime_lock_path=missing_lock,
        )

    assert raised.value.gate is ProductionRuntimeGate.UNSUPPORTED_PLAN
    assert raised.value.missing_evidence_ids == ()


def test_production_loader_rejects_a_tampered_forensic_schedule_before_runtime_lock(
    tmp_path: Path,
) -> None:
    planned = _planned_claude_forensic_experiment()
    block = planned.schedule.blocks[0]
    runs = block.runs
    tampered_schedule = replace(
        planned.schedule,
        blocks=(
            replace(
                block,
                runs=(*runs[:2], replace(runs[2], variant_id="unapproved-variant")),
            ),
        ),
    )

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(
            replace(planned, schedule=tampered_schedule),
            runtime_lock_path=tmp_path / "must-not-be-read.json",
        )

    assert raised.value.gate is ProductionRuntimeGate.UNSUPPORTED_PLAN


def test_production_loader_rejects_tampered_forensic_policies_before_runtime_lock(
    tmp_path: Path,
) -> None:
    planned = _planned_claude_forensic_experiment()
    tampered_attempt_policy = replace(
        planned.resolved_policies.attempt_policy,
        max_attempts_per_coding_task=9,
    )
    tampered_policies = replace(
        planned.resolved_policies,
        attempt_policy=tampered_attempt_policy,
        suite_attempt_policy=tampered_attempt_policy,
    )

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(
            replace(planned, resolved_policies=tampered_policies),
            runtime_lock_path=tmp_path / "must-not-be-read.json",
        )

    assert raised.value.gate is ProductionRuntimeGate.UNSUPPORTED_PLAN


def test_production_loader_reports_the_missing_repo_owned_runtime_lock_as_a_typed_gate(
    tmp_path: Path,
) -> None:
    missing_lock = tmp_path / "core-v1-batch-1.runtime-lock.json"

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(
            _planned_experiment(),
            runtime_lock_path=missing_lock,
        )

    assert raised.value.gate is ProductionRuntimeGate.RUNTIME_LOCK_UNAVAILABLE
    assert raised.value.missing_evidence_ids == (str(missing_lock),)


def _admit_bundled_locked_image(
    request: ContainerImageAdmissionRequest,
    *,
    docker_client_root: Path,
):
    lock = json.loads(DEFAULT_PRODUCTION_RUNTIME_LOCK_PATH.read_text(encoding="utf-8"))
    runtime = lock["runtime"]
    locked_images = [
        *(agent["image"] for agent in runtime["agents"]),
        runtime["evaluator"]["image"],
    ]
    locked_image = next(
        (
            image
            for image in locked_images
            if image["reference"] == request.image_reference
        ),
        None,
    )
    content_id = (
        locked_image["content_id"]
        if locked_image is not None
        else "sha256:" + request.image_reference.rsplit("@sha256:", 1)[1]
    )
    return _inspect_and_admit_container_image(
        request,
        docker_client_root=docker_client_root,
        command_runner=_AdmissionRunner(request, content_id),
        container_identity_factory=lambda: (
            "composition-bundled-lock-probe",
            "composition-bundled-lock-owner",
        ),
    )


def test_bundled_runtime_lock_binds_after_the_gateway_commitment_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime.inspect_and_admit_container_image",
        _admit_bundled_locked_image,
    )

    assert DEFAULT_PRODUCTION_RUNTIME_LOCK_PATH.is_file()
    runtime = load_production_formal_runtime(_planned_experiment())

    assert tuple(agent.coding_agent_id for agent in runtime.agents) == (
        "claude-code",
        "codex",
    )
    assert "SystemOfficialOAuthUserInteraction" not in vars(production_runtime)


def test_bundled_runtime_lock_binds_the_claude_forensic_subset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime.inspect_and_admit_container_image",
        _admit_bundled_locked_image,
    )

    runtime = load_production_formal_runtime(_planned_claude_forensic_experiment())

    assert tuple(agent.coding_agent_id for agent in runtime.agents) == ("claude-code",)


def test_bundled_runtime_lock_binds_long_v1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime.inspect_and_admit_container_image",
        _admit_bundled_locked_image,
    )

    planned = _planned_long_v1_experiment()
    assert planned.resolved_run_count == 24
    assert sum(
        len(scenario.coding_tasks)
        for scenario in planned.expanded_suite.repository_scenarios
        for _agent in planned.plan.coding_agent_ids
        for _variant in planned.plan.variants
    ) == 270
    runtime = load_production_formal_runtime(planned)

    assert tuple(agent.coding_agent_id for agent in runtime.agents) == (
        "claude-code",
        "codex",
    )


def test_long_v1_production_plan_gate_rejects_a_near_miss_before_runtime_lock(
    tmp_path: Path,
) -> None:
    planned = _planned_long_v1_experiment()
    unsupported = replace(
        planned,
        plan=replace(planned.plan, randomization_seed=1732),
    )

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(
            unsupported,
            runtime_lock_path=tmp_path / "must-not-be-read.json",
        )

    assert raised.value.gate is ProductionRuntimeGate.UNSUPPORTED_PLAN


@pytest.mark.parametrize(
    ("attribute", "source"),
    (
        (
            "DEFAULT_LONG_V1_EVALUATOR_CATALOG_PATH",
            DEFAULT_LONG_V1_EVALUATOR_CATALOG_PATH,
        ),
        (
            "DEFAULT_LONG_V1_EVALUATOR_IMAGE_BUILD_LOCK_PATH",
            DEFAULT_LONG_V1_EVALUATOR_IMAGE_BUILD_LOCK_PATH,
        ),
    ),
)
def test_long_v1_production_gate_rejects_exact_catalog_or_build_lock_byte_drift(
    attribute: str,
    source: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    changed = tmp_path / source.name
    changed.write_bytes(source.read_bytes() + b"\n")
    monkeypatch.setattr(production_runtime, attribute, changed)

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(_planned_long_v1_experiment())

    assert raised.value.gate is ProductionRuntimeGate.RUNTIME_LOCK_INVALID


def test_installed_cli_builds_a_manifest_from_the_current_repo_owned_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime.inspect_and_admit_container_image",
        _admit_bundled_locked_image,
    )
    output_manifest = tmp_path / "bound-experiment.json"
    stdout = io.StringIO()
    stderr = io.StringIO()

    result = main(
        [
            "plan",
            "--plan",
            str(PLAN_MANIFEST),
            "--suite",
            str(SUITE_MANIFEST),
            "--scenario-store",
            str(SCENARIO_STORE),
            "--output-manifest",
            str(output_manifest),
            "--bind-production-runtime",
        ],
        stdout=stdout,
        stderr=stderr,
    )

    assert result == 0
    assert "PLAN ONLY" in stdout.getvalue()
    assert stderr.getvalue() == ""
    assert json.loads(output_manifest.read_text(encoding="utf-8"))["runtime"] is not None
    assert "SystemOfficialOAuthUserInteraction" not in vars(production_runtime)


def test_installed_cli_builds_byte_identical_forensic_manifests_from_the_current_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime.inspect_and_admit_container_image",
        _admit_bundled_locked_image,
    )
    outputs = (
        tmp_path / "claude-forensic-first.json",
        tmp_path / "claude-forensic-second.json",
    )

    for output in outputs:
        stderr = io.StringIO()
        result = main(
            [
                "plan",
                "--plan",
                str(CLAUDE_FORENSIC_PLAN_MANIFEST),
                "--suite",
                str(SUITE_MANIFEST),
                "--scenario-store",
                str(SCENARIO_STORE),
                "--output-manifest",
                str(output),
                "--bind-production-runtime",
            ],
            stdout=io.StringIO(),
            stderr=stderr,
        )

        assert result == 0
        assert stderr.getvalue() == ""
        assert output.is_file()

    assert outputs[0].read_bytes() == outputs[1].read_bytes()


def test_claude_forensic_plan_manifest_is_production_bound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime.inspect_and_admit_container_image",
        _admit_bundled_locked_image,
    )
    manifest = tmp_path / "claude-forensic.json"
    stderr = io.StringIO()

    result = main(
        [
            "plan",
            "--plan",
            str(CLAUDE_FORENSIC_PLAN_MANIFEST),
            "--suite",
            str(SUITE_MANIFEST),
            "--scenario-store",
            str(SCENARIO_STORE),
            "--output-manifest",
            str(manifest),
            "--bind-production-runtime",
        ],
        stdout=io.StringIO(),
        stderr=stderr,
    )

    assert result == 0
    assert stderr.getvalue() == ""
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert payload["plan"]["plan_id"] == "core-v1-claude-d79-forensic-rerun-v1"
    assert payload["runtime"] is not None


class _AdmissionRunner:
    def __init__(self, request: ContainerImageAdmissionRequest, content_id: str) -> None:
        self._content_id = content_id
        self._report = {
            "schema_version": 1,
            "python_version": request.expected_python_version,
            "node_version": request.expected_node_version,
            "cli_versions": [
                {
                    "cli_id": value.cli_id,
                    "executable_path": str(value.executable_path),
                    "version": value.version,
                }
                for value in request.expected_cli_versions
            ],
            "dependency_versions": [
                {"name": value.name, "version": value.version}
                for value in request.expected_dependency_versions
            ],
            "tools": [
                {
                    "executable": value.executable,
                    "container_path": str(value.container_path),
                    "content_sha256": value.content_sha256,
                    "version": value.version,
                    "source_revision": value.source_revision,
                }
                for value in request.expected_tools
            ],
        }

    def __call__(self, command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        arguments = command[1:]
        if arguments[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(
                command,
                0,
                f"{self._content_id}\tlinux\tarm64\n",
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


def _write_complete_runtime_lock(path: Path) -> dict[str, str]:
    lock = json.loads(DEFAULT_PRODUCTION_RUNTIME_LOCK_PATH.read_text(encoding="utf-8"))
    project_oauth_source = build_project_oauth_source_runtime_configuration(
        helper_executable=Path(
            "/Users/test/.agent-memory-lab/oauth/bin/" "agent-memory-lab-oauth-keychain"
        ),
        helper_content_sha256="9" * 64,
        lock_root=Path("/Users/test/.agent-memory-lab/oauth/locks"),
    )
    claude_live_result = serialize_claude_ready_reuse_live_result(
        passing_claude_ready_evidence(project_oauth_source),
        runtime_binding=build_current_oauth_feasibility_runtime_binding(
            AgentProvider.CLAUDE_CODE,
            project_oauth_source=project_oauth_source,
        ),
    )
    codex_live_result = serialize_codex_ready_reuse_live_result(
        passing_codex_ready_evidence(project_oauth_source),
        runtime_binding=build_current_oauth_feasibility_runtime_binding(
            AgentProvider.CODEX,
            project_oauth_source=project_oauth_source,
        ),
    )
    hook_payload, exit_code = live_runner.run_acknowledged(_drivers(project_oauth_source))
    assert exit_code == 0
    parsed_hook_evidence = parse_provider_hook_live_result(
        json.dumps(hook_payload, sort_keys=True, separators=(",", ":")).encode()
    )
    provider_evidence = {item.provider_id: item for item in parsed_hook_evidence.providers}
    pins = {
        entry["pin_id"]: f"{index:x}" * 64
        for index, entry in enumerate(lock["required_pins"], start=1)
    }
    pins["claude-declared-gateways-oauth-refresh"] = hashlib.sha256(claude_live_result).hexdigest()
    pins["codex-declared-gateways-oauth-refresh"] = hashlib.sha256(codex_live_result).hexdigest()
    pins["production-project-oauth-source"] = project_oauth_source.profile.content_sha256
    for provider_id, model_pin, hook_pin in (
        (
            "claude-code",
            "claude-model-configuration",
            "claude-provider-native-hook-cadence-effect",
        ),
        (
            "codex",
            "codex-model-configuration",
            "codex-provider-native-hook-cadence-effect",
        ),
    ):
        digest = provider_evidence[provider_id].hook_cadence_effect_content_sha256
        pins[model_pin] = digest
        pins[hook_pin] = digest
    for entry in lock["required_pins"]:
        entry["content_sha256"] = pins[entry["pin_id"]]
    agent_image = {
        "evidence_pin_id": "production-agent-image",
        "reference": "example.invalid/production-agent@sha256:" + "a" * 64,
        "content_id": "sha256:" + "b" * 64,
        "platform": "linux/arm64",
        "python_version": "3.11.9",
        "node_version": "v22.17.0",
        "cli_versions": [
            {
                "cli_id": "claude",
                "executable_path": "/usr/local/bin/claude",
                "version": "2.1.185",
            },
            {
                "cli_id": "codex",
                "executable_path": "/usr/local/bin/codex",
                "version": "0.144.1",
            },
        ],
        "dependency_versions": [],
        "tools": [
            {
                "executable": "aiwiki-toolkit",
                "container_path": "/opt/agent-memory-lab/raw-tools/aiwiki-toolkit.pyz",
                "content_sha256": (
                    "7478ed7e49a5699e49488c395c638938a3a52a2014e086f693060e2c41627b47"
                ),
                "version": "0.1.40",
                "source_revision": "b6607b01140b095481a0aeaf733ae8553fea94e9",
            }
        ],
    }
    evaluator_image = {
        "evidence_pin_id": "production-evaluator-image",
        "reference": "example.invalid/production-evaluator@sha256:" + "c" * 64,
        "content_id": "sha256:" + "d" * 64,
        "platform": "linux/arm64",
        "python_version": "3.11.9",
        "node_version": "v22.17.0",
        "cli_versions": [],
        "dependency_versions": [],
        "tools": [],
    }
    lock["runtime"] = {
        "oauth_feasibility_live_results": {
            "claude-code": json.loads(claude_live_result),
            "codex": json.loads(codex_live_result),
        },
        "provider_hook_live_result": hook_payload,
        "project_oauth_source": (
            project_oauth_source_runtime_configuration_payload(project_oauth_source)
        ),
        "gateway_image": None,
        "gateway_profiles": [],
        "agents": [
            {
                "coding_agent_id": "claude-code",
                "provider_id": "claude-code",
                "executable_path": "/usr/local/bin/claude",
                "requested_model_id": provider_evidence["claude-code"].requested_model_id,
                "resolved_model_id": provider_evidence["claude-code"].resolved_model_id,
                "model_request_parameters": [
                    {"name": item.name, "value": item.value}
                    for item in provider_evidence["claude-code"].model_request_parameters
                ],
                "model_evidence_pin_id": "claude-model-configuration",
                "hook_cadence_effect_evidence": {
                    "evidence_id": "claude-live-hooks-v1",
                    "native_hook_contract_version": "claude-code-2.1.185-hooks",
                    "content_sha256": pins["claude-provider-native-hook-cadence-effect"],
                    "evidence_pin_id": "claude-provider-native-hook-cadence-effect",
                },
                "image": agent_image,
            },
            {
                "coding_agent_id": "codex",
                "provider_id": "codex",
                "executable_path": "/usr/local/bin/codex",
                "requested_model_id": provider_evidence["codex"].requested_model_id,
                "resolved_model_id": provider_evidence["codex"].resolved_model_id,
                "model_request_parameters": [
                    {"name": item.name, "value": item.value}
                    for item in provider_evidence["codex"].model_request_parameters
                ],
                "model_evidence_pin_id": "codex-model-configuration",
                "hook_cadence_effect_evidence": {
                    "evidence_id": "codex-live-hooks-v1",
                    "native_hook_contract_version": "codex-cli-0.144.1-hooks",
                    "content_sha256": pins["codex-provider-native-hook-cadence-effect"],
                    "evidence_pin_id": "codex-provider-native-hook-cadence-effect",
                },
                "image": agent_image,
            },
        ],
        "evaluator": {
            "evaluator_id": "pytest",
            "configuration_sha256": "a" * 64,
            "image": evaluator_image,
        },
        "mechanisms": [
            {"mechanism_id": "none", "configuration_sha256": "b" * 64},
            {
                "mechanism_id": "ai_wiki_no_router@b6607b0-default-v1",
                "configuration_sha256": "c" * 64,
            },
            {
                "mechanism_id": "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
                "configuration_sha256": "d" * 64,
            },
        ],
        "execution_environment": {
            "implementation_id": "docker-pinned-production",
            "implementation_version": "1",
            "configuration_sha256": "e" * 64,
            "evidence_pin_id": "production-execution-environment",
            "feasibility_pin_ids": [
                "claude-declared-gateways-oauth-refresh",
                "codex-declared-gateways-oauth-refresh",
            ],
            "agent_network_mode": "declared_provider_gateways_only",
            "evaluator_network_mode": "none",
            "model_gateway_contracts": [
                {"contract_id": "anthropic-model-gateway-v1", "content_sha256": "1" * 64},
                {"contract_id": "openai-model-gateway-v1", "content_sha256": "2" * 64},
            ],
            "oauth_gateway_contracts": [
                {"contract_id": "anthropic-oauth-gateway-v1", "content_sha256": "3" * 64},
                {"contract_id": "openai-oauth-gateway-v1", "content_sha256": "4" * 64},
            ],
            "credential_materialization_profiles": [
                {
                    "contract_id": profile.contract_id,
                    "content_sha256": profile.content_sha256,
                }
                for profile in project_oauth_source.materialization_profiles
            ],
            "project_oauth_source_profile": {
                "contract_id": project_oauth_source.profile.contract_id,
                "content_sha256": (project_oauth_source.profile.content_sha256),
            },
            "mount_profile": {
                "contract_id": "production-mounts-v1",
                "content_sha256": "6" * 64,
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
                "contract_id": "bounded-production-cleanup-v1",
                "content_sha256": "7" * 64,
            },
        },
    }
    path.write_text(json.dumps(lock, sort_keys=True), encoding="utf-8")
    return pins


def _runtime_image_pin(image: dict[str, object], *, image_role: str) -> str:
    payload = {
        "reference": image["reference"],
        "content_id": image["content_id"],
        "platform": image["platform"],
        "python_version": image["python_version"],
        "node_version": image["node_version"],
        "cli_versions": [
            {
                "cli_id": item["cli_id"],
                "executable_path": item["executable_path"],
                "version": item["version"],
            }
            for item in image["cli_versions"]  # type: ignore[union-attr]
        ],
        "dependency_versions": image["dependency_versions"],
        "tools": image["tools"],
        "image_role": image_role,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def test_arbitrary_non_null_pins_are_rejected_before_image_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock_path = tmp_path / "complete.runtime-lock.json"
    _write_complete_runtime_lock(lock_path)
    admissions: list[str] = []

    def admit(request: ContainerImageAdmissionRequest, *, docker_client_root: Path):
        admissions.append(request.image_reference)
        content_id = "sha256:" + ("b" if "agent" in request.image_reference else "d") * 64
        return _inspect_and_admit_container_image(
            request,
            docker_client_root=docker_client_root,
            command_runner=_AdmissionRunner(request, content_id),
            container_identity_factory=lambda: (
                f"composition-probe-{len(admissions)}",
                f"composition-owner-{len(admissions)}",
            ),
        )

    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime.inspect_and_admit_container_image",
        admit,
    )

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(
            _planned_experiment(),
            runtime_lock_path=lock_path,
        )

    assert raised.value.gate is ProductionRuntimeGate.RUNTIME_LOCK_INVALID
    assert admissions == []


def test_synthetic_live_drivers_cannot_bind_a_different_production_agent_image(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock_path = tmp_path / "synthetic-live-evidence.runtime-lock.json"
    _write_complete_runtime_lock(lock_path)
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    agent_image = lock["runtime"]["agents"][0]["image"]
    image_pin = _runtime_image_pin(agent_image, image_role="agent")
    for entry in lock["required_pins"]:
        if entry["pin_id"] == "production-agent-image":
            entry["content_sha256"] = image_pin
    lock_path.write_text(json.dumps(lock, sort_keys=True), encoding="utf-8")
    admissions: list[str] = []
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime.inspect_and_admit_container_image",
        lambda *_arguments, **_keywords: admissions.append("called"),
    )

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(
            _planned_experiment(),
            runtime_lock_path=lock_path,
        )

    assert raised.value.gate is ProductionRuntimeGate.RUNTIME_LOCK_INVALID
    assert "live hook evidence image" in str(raised.value)
    assert admissions == []
