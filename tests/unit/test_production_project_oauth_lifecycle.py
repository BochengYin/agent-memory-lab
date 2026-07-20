from __future__ import annotations

import json
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    CredentialBootstrapMethod,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CodexProjectOAuthEnrollment,
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainState,
    ProjectOAuthKeychainStore,
    ProjectOAuthKeychainStoreFailed,
)
from agent_memory_lab.cli.build_application import (
    ExecutionAgentImageBinding,
    ExecutionEnvironmentConstructionSpec,
    ExecutionEvaluatorBinding,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerImageAdmissionRequest,
    TrustedContainerImageAdmission,
    _inspect_and_admit_container_image,
)
from agent_memory_lab.execution.environment_cleanup import EnvironmentCleanupCommand
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.experiment_orchestrator.execute_run import (
    FormalRunEnvironmentRequest,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from agent_memory_lab.implementations.evaluators.pytest_evaluator import (
    PytestEvaluator,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    DockerOAuthProcessCapture,
    SubprocessDockerReusableOAuthTransport,
)
from agent_memory_lab.implementations.execution.production_docker import (
    DockerExecutionError,
    ProductionDockerExecutionEnvironment,
    ProductionDockerExecutionEnvironmentRuntime,
)
from agent_memory_lab.interfaces.execution_environment import (
    CodingTaskEnvironmentOpenError,
)
from agent_memory_lab.model_gateway import (
    FixedWindowRatePolicy,
    ModelRuntimeDeclaration,
    OAuthBootstrapGatewayPolicy,
    RateWindowOrigin,
    build_subscription_attempt_gateway_policy,
)
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile,
    production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
from agent_memory_lab.model_gateway.topology import build_declared_gateway_bundle
from agent_memory_lab.models.execution import (
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
)
from agent_memory_lab.models.experiment import (
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    RuntimeContractPin,
    ScheduledBenchmarkRun,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.models.run_records import EnvironmentResourceDisposition
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)
from tests.unit.test_production_gateway_runtime import FakeGatewayControlRunner

_SECRET_WIRE_HEADER = b"AML-OAUTH-SECRETS-V1\x00"


@dataclass
class _StoredItem:
    value: bytearray


class _KeychainTransaction:
    def __init__(
        self,
        backend: _KeychainBackend,
        location: object,
    ) -> None:
        self._backend = backend
        self._location = location
        self._closed = False

    def read(
        self,
        *,
        maximum_bytes: int,
        absolute_deadline_monotonic: float | None = None,
    ) -> bytearray | None:
        del absolute_deadline_monotonic
        assert not self._closed
        self._backend.events.append("keychain:read")
        item = self._backend.items.get(self._location)
        if item is None:
            return None
        assert len(item.value) <= maximum_bytes
        return bytearray(item.value)

    def create(self, value: bytearray) -> None:
        assert not self._closed
        self._backend.items[self._location] = _StoredItem(bytearray(value))
        self._backend.events.append("keychain:create")

    def replace(
        self,
        value: bytearray,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> None:
        del absolute_deadline_monotonic
        assert not self._closed
        assert self._location in self._backend.items
        self._backend.replace_count += 1
        if self._backend.replace_count in self._backend.failing_replaces:
            raise RuntimeError("synthetic keychain replacement failure")
        self._backend.items[self._location] = _StoredItem(bytearray(value))
        self._backend.events.append(f"keychain:replace:{self._backend.replace_count}")

    def close(self) -> None:
        assert not self._closed
        if self._backend.close_failures_remaining:
            self._backend.close_failures_remaining -= 1
            raise RuntimeError("synthetic keychain close failure")
        self._closed = True
        self._backend.locked = False
        self._backend.events.append("keychain:close")


class _KeychainBackend:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.items: dict[object, _StoredItem] = {}
        self.locked = False
        self.replace_count = 0
        self.failing_replaces: set[int] = set()
        self.close_failures_remaining = 0

    def open_exclusive(self, *, location: object) -> _KeychainTransaction:
        if self.locked:
            raise ProjectOAuthKeychainLeaseBusy()
        self.locked = True
        self.events.append("keychain:open")
        return _KeychainTransaction(self, location)


class _ReusableOAuthRunner:
    def __init__(
        self,
        *,
        events: list[str],
        auth_json: bytes,
    ) -> None:
        self._events = events
        self._auth_json = auth_json
        self._scanner_values = _codex_scanned_values()
        self.observed_deadlines: list[float] = []

    def prepare_store(self, **_arguments: object) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(
            _arguments["request"].absolute_work_deadline_monotonic  # type: ignore[attr-defined]
        )
        self._events.append("oauth:prepare")
        return _capture()

    def materialize_codex_auth_json(
        self,
        *,
        auth_json: bytearray,
        **_arguments: object,
    ) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(
            _arguments["request"].absolute_work_deadline_monotonic  # type: ignore[attr-defined]
        )
        assert bytes(auth_json) == self._auth_json
        self._events.append("oauth:materialize")
        return _capture()

    def materialize_claude_refresh_token(
        self,
        **_arguments: object,
    ) -> DockerOAuthProcessCapture:
        raise AssertionError("this focused test uses Codex")

    def stop_reusable_provider_processes(
        self,
        **_arguments: object,
    ) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(
            _arguments["request"].absolute_work_deadline_monotonic  # type: ignore[attr-defined]
        )
        self._events.append("oauth:stop-provider")
        return _capture()

    def read_credentials(self, **_arguments: object) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(
            _arguments["request"].absolute_work_deadline_monotonic  # type: ignore[attr-defined]
        )
        self._events.append("oauth:scan")
        return _capture(stdout=_wire(self._scanner_values))

    def export_rotation_payload(
        self,
        **_arguments: object,
    ) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(
            _arguments["request"].absolute_work_deadline_monotonic  # type: ignore[attr-defined]
        )
        self._events.append("oauth:export")
        return DockerOAuthProcessCapture(
            returncode=0,
            stdout=bytearray(self._auth_json),
            stderr=bytearray(),
            process_reaped=True,
        )


class _GatewayRuntime:
    def __init__(
        self,
        *,
        gateway_bundle: object,
        events: list[str],
    ) -> None:
        self.gateway_bundle = gateway_bundle
        self.deployment = SimpleNamespace(agent_network_id="internal-agent-network")
        self.deployment_closed = False
        self._events = events

    def open_oauth_bootstrap(self, *, bootstrap_id: str) -> object:
        assert bootstrap_id.endswith(":bootstrap")
        self._events.append("gateway:bootstrap-open")
        return SimpleNamespace(work_deadline_monotonic=30.0)

    def remaining_oauth_bootstrap_work_seconds(self) -> float:
        return 30.0

    def close_oauth_bootstrap(self) -> object:
        self._events.append("gateway:bootstrap-close")
        return object()

    def close_deployment(self, *, operation_timeout_seconds: float) -> None:
        assert operation_timeout_seconds > 0
        self._events.append("gateway:close")
        self.deployment_closed = True


class _ProjectGatewayDockerRunner(FakeGatewayControlRunner):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self._lifecycle_events = events
        self._labels_by_identity: dict[str, dict[str, str]] = {}
        self._agent_container_id = "c" * 64

    @staticmethod
    def _labels(arguments: tuple[str, ...]) -> dict[str, str]:
        return {
            value.split("=", 1)[0]: value.split("=", 1)[1]
            for index, value in enumerate(arguments)
            if index and arguments[index - 1] == "--label" and "=" in value
        }

    def _response(
        self,
        command: str,
        request: dict[str, object],
    ) -> dict[str, object]:
        self._lifecycle_events.append(f"gateway-control:{command}")
        return super()._response(command, request)

    def __call__(
        self,
        arguments: tuple[str, ...],
        timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        if arguments[1:3] == ("network", "create"):
            identity = "1" * 64 if "--internal" in arguments else "2" * 64
            self._labels_by_identity[identity] = self._labels(arguments)
        elif (
            arguments[1] == "create"
            and "agent-memory-lab.resource-role=declared-gateway" in arguments
        ):
            self._labels_by_identity["a" * 64] = self._labels(arguments)
        if (
            arguments[1:4] == ("inspect", "--format", "{{json .Config.Labels}}")
            and arguments[-1] in self._labels_by_identity
            and arguments[-1] not in self.removed_resources
        ):
            self.calls.append((arguments, timeout))
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(self._labels_by_identity[arguments[-1]]),
                "",
            )
        if (
            arguments[1:4] == ("network", "inspect", "--format")
            and arguments[-1] in self._labels_by_identity
            and arguments[-1] not in self.removed_resources
        ):
            self.calls.append((arguments, timeout))
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(self._labels_by_identity[arguments[-1]]),
                "",
            )
        if arguments[1] == "create" and "agent-memory-lab.resource-role=agent" in arguments:
            self._agent_container_id = arguments[arguments.index("--name") + 1]
            self.calls.append((arguments, timeout))
            return subprocess.CompletedProcess(
                arguments,
                0,
                "c" * 64 + "\n",
                "",
            )
        if arguments[1] == "exec" and self._agent_container_id in arguments[2:6]:
            self.calls.append((arguments, timeout))
            if "os.kill" in arguments[-1]:
                self._lifecycle_events.append("agent:stop")
                output = ""
            else:
                self._lifecycle_events.append("agent:observe")
                output = "0\n"
            return subprocess.CompletedProcess(arguments, 0, output, "")
        if arguments[1] in {"pause", "unpause"}:
            self.calls.append((arguments, timeout))
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if arguments[1:3] == ("rm", "-f") and arguments[-1] == self._agent_container_id:
            self.calls.append((arguments, timeout))
            self._lifecycle_events.append("docker:remove-agent")
            return subprocess.CompletedProcess(
                arguments,
                0,
                self._agent_container_id + "\n",
                "",
            )
        return super().__call__(arguments, timeout)


def test_project_oauth_ready_preflight_happens_before_artifact_or_resource_creation(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    profile = _project_gateway_profile(tmp_path)
    backend = _KeychainBackend(events)
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "a" * 64,
    )
    candidate = tmp_path / "candidate-that-must-not-be-read"
    docker_calls: list[tuple[str, ...]] = []
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-project-oauth-not-ready",
        agent_image=_trusted_image(
            tmp_path,
            label="project-not-ready-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="project-not-ready-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        gateway_profile=profile,
        project_oauth_keychain_store=store,
        reusable_oauth_transport=SubprocessDockerReusableOAuthTransport(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            process_runner=_ReusableOAuthRunner(
                events=events,
                auth_json=_codex_auth_json(),
            ),
        ),
        secret_registry=secret_filter.credential_secret_registry_capability(),
        command_runner=lambda arguments, _timeout: (
            docker_calls.append(arguments)
            or subprocess.CompletedProcess(arguments, 0, "unexpected", "")
        ),
    )

    with pytest.raises(CodingTaskEnvironmentOpenError) as raised:
        execution.open_coding_task_environment(
            OpenCodingTaskEnvironmentRequest(
                candidate_source=candidate,
                task_position=1,
                policy_resolution_id="policy-1",
                policies=_resolved_policies(),
                coding_task_id="task-1",
            )
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED
    assert docker_calls == []
    assert events == ["keychain:open", "keychain:read", "keychain:close"]


def test_formal_gateway_runner_reserves_cleanup_inside_parent_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.implementations.execution import production_docker

    observed: dict[str, object] = {}

    def bounded_runner(
        arguments: tuple[str, ...],
        **options: object,
    ) -> object:
        observed["arguments"] = arguments
        observed.update(options)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(production_docker.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(
        production_docker,
        "run_bounded_subprocess",
        bounded_runner,
    )

    completed = production_docker._run_docker_command_at_absolute_deadline(
        ("docker", "version"),
        110.0,
    )

    assert completed.returncode == 0
    assert observed["timeout_seconds"] == 9.0
    assert observed["absolute_deadline_monotonic"] == 109.0
    assert observed["termination_timeout_seconds"] == 1.0


@pytest.mark.parametrize(
    "agent_removal_succeeds",
    (True, False),
    ids=("removal-proven", "removal-unproven"),
)
def test_zero_attempt_close_releases_ready_only_when_agent_tmpfs_removal_is_proven(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    agent_removal_succeeds: bool,
) -> None:
    events: list[str] = []
    auth_json = _codex_auth_json()
    backend = _KeychainBackend(events)
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "a" * 64,
    )
    store.enroll_codex(CodexProjectOAuthEnrollment(auth_json=bytearray(auth_json)))
    events.clear()
    backend.replace_count = 0
    profile = _project_gateway_profile(tmp_path)
    gateway_instances: list[_GatewayRuntime] = []
    absolute_gateway_runners: list[object] = []

    def open_gateway(**arguments: object) -> _GatewayRuntime:
        events.append("gateway:open")
        absolute_gateway_runners.append(arguments["absolute_deadline_command_runner"])
        runtime = _GatewayRuntime(
            gateway_bundle=arguments["gateway_bundle"],
            events=events,
        )
        gateway_instances.append(runtime)
        return runtime

    monkeypatch.setattr(
        "agent_memory_lab.implementations.execution.production_docker."
        "ProductionDeclaredGatewayRuntime.open_deployment",
        open_gateway,
    )
    docker_runner = _DockerLifecycleRunner()

    def run_docker(
        arguments: tuple[str, ...],
        timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        if arguments[1:3] == ("rm", "-f"):
            events.append("docker:remove-agent")
            if not agent_removal_succeeds:
                return subprocess.CompletedProcess(
                    arguments,
                    1,
                    "",
                    "synthetic removal failure",
                )
        return docker_runner(arguments, timeout)

    secret_filter = RejectingExactValueRunRecordSecretFilter()
    candidate = tmp_path / "candidate-zero-attempt"
    candidate.mkdir()
    oauth_runner = _ReusableOAuthRunner(
        events=events,
        auth_json=auth_json,
    )
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-project-oauth-zero-attempt",
        agent_image=_trusted_image(
            tmp_path,
            label="project-zero-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="project-zero-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        gateway_profile=profile,
        project_oauth_keychain_store=store,
        reusable_oauth_transport=SubprocessDockerReusableOAuthTransport(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            process_runner=oauth_runner,
            monotonic_clock=lambda: 0.0,
        ),
        secret_registry=secret_filter.credential_secret_registry_capability(),
        command_runner=run_docker,
        monotonic_clock=lambda: 0.0,
    )

    task = execution.open_coding_task_environment(
        OpenCodingTaskEnvironmentRequest(
            candidate_source=candidate,
            task_position=1,
            policy_resolution_id="policy-1",
            policies=_resolved_policies(),
            coding_task_id="task-1",
        )
    )

    assert backend.locked is True
    assert "oauth:export" in events
    assert len(absolute_gateway_runners) == 1
    assert callable(absolute_gateway_runners[0])
    assert oauth_runner.observed_deadlines == [30.0] * 5
    assert (
        events.index("keychain:replace:1")
        < events.index("gateway:bootstrap-open")
        < events.index("oauth:materialize")
        < events.index("oauth:stop-provider")
        < events.index("oauth:scan")
        < events.index("oauth:export")
        < events.index("gateway:bootstrap-close")
    )
    assert backend.replace_count == 2

    if not agent_removal_succeeds:
        with pytest.raises(
            DockerExecutionError,
            match="environment destruction was not proven",
        ):
            task.close()

        assert gateway_instances[0].deployment_closed is True
        assert backend.locked is False
        assert backend.replace_count == 3
        assert (
            events.index("docker:remove-agent")
            < events.index("keychain:replace:3")
            < events.index("gateway:close")
        )
        with pytest.raises(
            ProjectOAuthKeychainStoreFailed,
            match="credential_state_uncertain",
        ):
            store.require_ready(AgentProvider.CODEX)
        return

    result = task.close()

    assert result.close_evidence.environment_closed is True
    assert gateway_instances[0].deployment_closed is True
    assert backend.locked is False
    assert backend.replace_count == 3
    assert (
        events.index("docker:remove-agent")
        < events.index("keychain:replace:3")
        < events.index("gateway:close")
    )
    readiness = store.require_ready(AgentProvider.CODEX)
    assert readiness.state is ProjectOAuthKeychainState.READY
    assert readiness.generation == 2


def test_attempt_rotation_is_persisted_after_process_stop_and_before_usage_seal(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    auth_json = _codex_auth_json()
    backend = _KeychainBackend(events)
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "a" * 64,
    )
    store.enroll_codex(CodexProjectOAuthEnrollment(auth_json=bytearray(auth_json)))
    events.clear()
    backend.replace_count = 0
    profile = _project_gateway_profile(tmp_path)
    docker_runner = _ProjectGatewayDockerRunner(events)
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    candidate = tmp_path / "candidate-attempt"
    candidate.mkdir()
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-project-oauth-attempt",
        agent_image=_trusted_image(
            tmp_path,
            label="project-attempt-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="project-attempt-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        gateway_profile=profile,
        project_oauth_keychain_store=store,
        reusable_oauth_transport=SubprocessDockerReusableOAuthTransport(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            process_runner=_ReusableOAuthRunner(
                events=events,
                auth_json=auth_json,
            ),
            monotonic_clock=lambda: 0.0,
        ),
        secret_registry=secret_filter.credential_secret_registry_capability(),
        command_runner=docker_runner,
        monotonic_clock=lambda: 0.0,
    )
    task = execution.open_coding_task_environment(
        OpenCodingTaskEnvironmentRequest(
            candidate_source=candidate,
            task_position=1,
            policy_resolution_id="policy-1",
            policies=_resolved_policies(),
            coding_task_id="task-1",
        )
    )
    events.clear()
    policies = _resolved_policies()

    with task.agent_phase(
        OpenAgentPhaseRequest(
            attempt_id="attempt-1",
            attempt_policy=policies.attempt_policy,
            phase_deadline_policy=policies.phase_deadline_policy,
        )
    ) as lease:
        pass

    assert (
        events.index("gateway-control:begin_revoke")
        < events.index("agent:stop")
        < events.index("oauth:export")
        < events.index("gateway-control:seal_usage")
    )
    assert (
        lease.evidence.credential_rotation_registration.secret_registration.generation_id
        == "attempt-1:oauth-rotation"
    )
    assert backend.replace_count == 3
    task.close()
    readiness = store.require_ready(AgentProvider.CODEX)
    assert readiness.state is ProjectOAuthKeychainState.READY
    assert readiness.generation == 3


def test_initial_writeback_failure_is_reported_as_unproven_and_stays_uncertain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    auth_json = _codex_auth_json()
    backend = _KeychainBackend(events)
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "a" * 64,
    )
    store.enroll_codex(CodexProjectOAuthEnrollment(auth_json=bytearray(auth_json)))
    events.clear()
    backend.replace_count = 0
    backend.failing_replaces.add(2)
    profile = _project_gateway_profile(tmp_path)

    def open_gateway(**arguments: object) -> _GatewayRuntime:
        events.append("gateway:open")
        return _GatewayRuntime(
            gateway_bundle=arguments["gateway_bundle"],
            events=events,
        )

    monkeypatch.setattr(
        "agent_memory_lab.implementations.execution.production_docker."
        "ProductionDeclaredGatewayRuntime.open_deployment",
        open_gateway,
    )
    docker_runner = _DockerLifecycleRunner()

    def run_docker(
        arguments: tuple[str, ...],
        timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        if arguments[1:3] == ("rm", "-f"):
            events.append("docker:remove-agent")
        return docker_runner(arguments, timeout)

    secret_filter = RejectingExactValueRunRecordSecretFilter()
    candidate = tmp_path / "candidate-writeback-failure"
    candidate.mkdir()
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-project-oauth-writeback-failure",
        agent_image=_trusted_image(
            tmp_path,
            label="project-writeback-failure-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="project-writeback-failure-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        gateway_profile=profile,
        project_oauth_keychain_store=store,
        reusable_oauth_transport=SubprocessDockerReusableOAuthTransport(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            process_runner=_ReusableOAuthRunner(
                events=events,
                auth_json=auth_json,
            ),
            monotonic_clock=lambda: 0.0,
        ),
        secret_registry=secret_filter.credential_secret_registry_capability(),
        command_runner=run_docker,
        monotonic_clock=lambda: 0.0,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError) as raised:
        execution.open_coding_task_environment(
            OpenCodingTaskEnvironmentRequest(
                candidate_source=candidate,
                task_position=1,
                policy_resolution_id="policy-1",
                policies=_resolved_policies(),
                coding_task_id="task-1",
            )
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
    assert raised.value.close_result is not None
    assert raised.value.close_result.close_evidence.evidence_integrity is False
    assert raised.value.close_result.close_evidence.environment_closed is False
    assert backend.locked is False
    assert events.index("docker:remove-agent") < events.index("gateway:close")
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match="credential_state_uncertain",
    ):
        store.require_ready(AgentProvider.CODEX)


def test_formal_runtime_composes_only_the_admitted_project_oauth_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = _project_gateway_profile(tmp_path)
    agent_image = _trusted_image(
        tmp_path,
        label="project-runtime-agent",
        content_character="a",
    )
    evaluator_image = _trusted_image(
        tmp_path,
        label="project-runtime-evaluator",
        content_character="d",
    )
    source = build_project_oauth_source_runtime_configuration(
        helper_executable=tmp_path / "agent-memory-lab-oauth-keychain",
        helper_content_sha256="e" * 64,
        lock_root=tmp_path / "oauth-locks",
    )
    declaration = ExecutionEnvironmentRuntimeDeclaration(
        implementation_id="docker-pinned-production",
        implementation_version="1",
        configuration_sha256="f" * 64,
        agent_network_mode=ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY,
        evaluator_network_mode=ExecutionNetworkMode.NONE,
        model_gateway_contracts=(profile.model_gateway_contract,),
        oauth_gateway_contracts=(profile.oauth_gateway_contract,),
        gateway_profile_contracts=(
            RuntimeContractPin(
                profile.profile_contract_id,
                profile.profile_content_sha256,
            ),
        ),
        attempt_gateway_policy_contracts=(
            RuntimeContractPin(
                profile.attempt_gateway_policy.policy_id,
                profile.attempt_gateway_policy.canonical_sha256,
            ),
        ),
        oauth_bootstrap_gateway_policy_contracts=(
            RuntimeContractPin(
                profile.oauth_bootstrap_gateway_policy.policy_id,
                profile.oauth_bootstrap_gateway_policy.canonical_sha256,
            ),
        ),
        credential_materialization_profiles=(profile.credential_materialization_profile,),
        mount_profile=RuntimeContractPin("mount-profile", "1" * 64),
        hook_relay_profile=RuntimeContractPin(
            HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        ),
        tool_mediator_profile=RuntimeContractPin(
            "tool-mediator-profile",
            "2" * 64,
        ),
        cleanup_profile=RuntimeContractPin("cleanup-profile", "3" * 64),
        project_oauth_source_profile=source.profile,
    )
    construction_spec = ExecutionEnvironmentConstructionSpec(
        declaration=declaration,
        agent_images=(ExecutionAgentImageBinding("codex", agent_image),),
        evaluator=ExecutionEvaluatorBinding(
            evaluator_id="pytest",
            configuration_sha256="4" * 64,
            image=evaluator_image,
            evaluator=PytestEvaluator(),
        ),
        gateway_profiles=(profile,),
        project_oauth_source=source,
    )
    runtime = ProductionDockerExecutionEnvironmentRuntime(construction_spec=construction_spec)
    captured: dict[str, object] = {}

    class Backend:
        def __init__(self, **arguments: object) -> None:
            captured["backend_arguments"] = arguments

    class Store:
        def __init__(self, *, backend: object) -> None:
            captured["store_backend"] = backend

    class Transport:
        def __init__(self) -> None:
            captured["transport"] = self

    sentinel_environment = object()

    def create_environment(**arguments: object) -> object:
        captured["environment_arguments"] = arguments
        return sentinel_environment

    cleanup = EnvironmentCleanupCommand(
        cleanup_id="test-cleanup",
        arguments=("/usr/bin/true",),
    )
    monkeypatch.setattr(
        "agent_memory_lab.implementations.execution.production_docker."
        "MacOSProjectOAuthKeychainBackend",
        Backend,
    )
    monkeypatch.setattr(
        "agent_memory_lab.implementations.execution.production_docker.ProjectOAuthKeychainStore",
        Store,
    )
    monkeypatch.setattr(
        "agent_memory_lab.implementations.execution.production_docker."
        "SubprocessDockerReusableOAuthTransport",
        Transport,
    )
    monkeypatch.setattr(
        "agent_memory_lab.implementations.execution.production_docker."
        "ProductionDockerExecutionEnvironment",
        create_environment,
    )
    monkeypatch.setattr(
        "agent_memory_lab.implementations.execution.production_docker._run_cleanup_command",
        lambda _run_id: cleanup,
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    registered_cleanup: list[EnvironmentCleanupCommand] = []

    created = runtime.create(
        FormalRunEnvironmentRequest(
            scheduled_run=ScheduledBenchmarkRun(
                run_id="run-project-source-composition",
                block_id="block-1",
                coding_agent_id="codex",
                scenario_id="scenario-1",
                repetition=1,
                variant_id="none",
                planned_ordinal=1,
            ),
            scenario=object(),  # type: ignore[arg-type]
            agent_image=agent_image,
            evaluator_image=evaluator_image,
            run_root=tmp_path / "run",
            register_run_record_secret_values=lambda _values: None,
            register_run_record_secret_owner=(secret_filter.register_owned_secret_values),
            run_record_secret_registry=(secret_filter.credential_secret_registry_capability()),
            register_environment_cleanup=registered_cleanup.append,
        )
    )

    assert created is sentinel_environment
    assert registered_cleanup == [cleanup]
    assert captured["backend_arguments"] == {
        "helper_executable": source.helper_executable,
        "helper_content_sha256": source.helper_content_sha256,
        "lock_root": source.lock_root,
        "platform": source.platform,
    }
    environment_arguments = captured["environment_arguments"]
    assert isinstance(environment_arguments, dict)
    assert environment_arguments["project_oauth_keychain_store"] is not None
    assert environment_arguments["reusable_oauth_transport"] is captured["transport"]
    assert environment_arguments["credential_materializer"] is None
    assert environment_arguments["credential_bootstrap_executor"] is None
    assert environment_arguments["credential_rotation_registrar"] is None


def test_formal_production_preflight_requires_ready_without_enrollment_or_ui(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    profile = _project_gateway_profile(tmp_path)
    agent_image = _trusted_image(
        tmp_path,
        label="project-preflight-agent",
        content_character="a",
    )
    evaluator_image = _trusted_image(
        tmp_path,
        label="project-preflight-evaluator",
        content_character="d",
    )
    source = build_project_oauth_source_runtime_configuration(
        helper_executable=tmp_path / "agent-memory-lab-oauth-keychain",
        helper_content_sha256="e" * 64,
        lock_root=tmp_path / "oauth-locks",
    )
    declaration = ExecutionEnvironmentRuntimeDeclaration(
        implementation_id="docker-pinned-production",
        implementation_version="1",
        configuration_sha256="f" * 64,
        agent_network_mode=(ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY),
        evaluator_network_mode=ExecutionNetworkMode.NONE,
        model_gateway_contracts=(profile.model_gateway_contract,),
        oauth_gateway_contracts=(profile.oauth_gateway_contract,),
        gateway_profile_contracts=(
            RuntimeContractPin(
                profile.profile_contract_id,
                profile.profile_content_sha256,
            ),
        ),
        attempt_gateway_policy_contracts=(
            RuntimeContractPin(
                profile.attempt_gateway_policy.policy_id,
                profile.attempt_gateway_policy.canonical_sha256,
            ),
        ),
        oauth_bootstrap_gateway_policy_contracts=(
            RuntimeContractPin(
                profile.oauth_bootstrap_gateway_policy.policy_id,
                profile.oauth_bootstrap_gateway_policy.canonical_sha256,
            ),
        ),
        credential_materialization_profiles=(profile.credential_materialization_profile,),
        mount_profile=RuntimeContractPin("mount-profile", "1" * 64),
        hook_relay_profile=RuntimeContractPin(
            HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        ),
        tool_mediator_profile=RuntimeContractPin(
            "tool-mediator-profile",
            "2" * 64,
        ),
        cleanup_profile=RuntimeContractPin(
            "cleanup-profile",
            "3" * 64,
        ),
        project_oauth_source_profile=source.profile,
    )
    runtime = ProductionDockerExecutionEnvironmentRuntime(
        construction_spec=ExecutionEnvironmentConstructionSpec(
            declaration=declaration,
            agent_images=(ExecutionAgentImageBinding("codex", agent_image),),
            evaluator=ExecutionEvaluatorBinding(
                evaluator_id="pytest",
                configuration_sha256="4" * 64,
                image=evaluator_image,
                evaluator=PytestEvaluator(),
            ),
            gateway_profiles=(profile,),
            project_oauth_source=source,
        )
    )
    backend = _KeychainBackend(events)
    ProjectOAuthKeychainStore(backend=backend).enroll_codex(
        CodexProjectOAuthEnrollment(auth_json=bytearray(_codex_auth_json()))
    )
    events.clear()
    backend.close_failures_remaining = 2
    captured_backend_arguments: dict[str, object] = {}

    def build_backend(**arguments: object) -> _KeychainBackend:
        captured_backend_arguments.update(arguments)
        return backend

    monkeypatch.setattr(
        "agent_memory_lab.implementations.execution.production_docker."
        "MacOSProjectOAuthKeychainBackend",
        build_backend,
    )

    with pytest.raises(
        ValueError,
        match="project OAuth source is not READY",
    ):
        runtime.preflight_before_artifact_creation()

    assert captured_backend_arguments == {
        "helper_executable": source.helper_executable,
        "helper_content_sha256": source.helper_content_sha256,
        "lock_root": source.lock_root,
        "platform": source.platform,
    }
    assert events == [
        "keychain:open",
        "keychain:read",
    ]
    assert backend.locked is True


def _project_gateway_profile(tmp_path: Path) -> ProductionGatewayProfile:
    base = _base_gateway_profile(tmp_path)
    materialization = build_project_oauth_materialization_profile(AgentProvider.CODEX)
    values = {
        "coding_agent_id": base.coding_agent_id,
        "provider": base.provider,
        "gateway_image": base.gateway_image,
        "sidecar_program": base.sidecar_program,
        "model_runtime": base.model_runtime,
        "attempt_gateway_policy": base.attempt_gateway_policy,
        "oauth_bootstrap_gateway_policy": base.oauth_bootstrap_gateway_policy,
        "model_gateway_contract": base.model_gateway_contract,
        "oauth_gateway_contract": base.oauth_gateway_contract,
        "credential_materialization_profile": RuntimeContractPin(
            materialization.profile_contract_id,
            materialization.profile_content_sha256,
        ),
        "requested_scopes": materialization.requested_scopes,
        "bootstrap_method": CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
        "profile_contract_id": "codex-project-oauth-gateway-profile-v1",
    }
    return ProductionGatewayProfile(
        **values,
        profile_content_sha256=production_gateway_profile_content_sha256(**values),
    )


class _ImageAdmissionRunner:
    def __init__(self, image_content_id: str) -> None:
        self._image_content_id = image_content_id

    def __call__(
        self,
        command: list[str],
        **_arguments: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = command[1:]
        if arguments[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(
                command,
                0,
                f"{self._image_content_id}\tlinux\tarm64\n",
                "",
            )
        if arguments and arguments[0] == "create":
            return subprocess.CompletedProcess(command, 0, "c" * 64 + "\n", "")
        if arguments[:2] == ["start", "--attach"]:
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    {
                        "schema_version": 1,
                        "python_version": "3.11.2",
                        "node_version": "v24.15.0",
                        "cli_versions": [],
                        "dependency_versions": [],
                        "tools": [],
                    },
                    sort_keys=True,
                )
                + "\n",
                "",
            )
        if arguments[:2] == ["rm", "--force"]:
            return subprocess.CompletedProcess(command, 0, "c" * 64 + "\n", "")
        if arguments and arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(command)


def _trusted_image(
    tmp_path: Path,
    *,
    label: str,
    content_character: str,
) -> TrustedContainerImageAdmission:
    request = ContainerImageAdmissionRequest(
        image_reference=f"example.invalid/{label}@sha256:" + "f" * 64,
        expected_platform="linux/arm64",
        expected_python_version="3.11.2",
        expected_node_version="v24.15.0",
        expected_cli_versions=(),
        expected_dependency_versions=(),
        expected_tools=(),
    )
    return _inspect_and_admit_container_image(
        request,
        docker_client_root=tmp_path / "admission" / label,
        command_runner=_ImageAdmissionRunner(
            "sha256:" + content_character * 64,
        ),
        container_identity_factory=lambda: (
            f"production-{label}-probe",
            f"production-{label}-owner",
        ),
    )


def _base_gateway_profile(tmp_path: Path) -> ProductionGatewayProfile:
    source = "setInterval(() => {}, 1000);"
    identity = CodingTaskGatewayIdentity(
        identity_id="profile-gateway",
        coding_task_id="profile-task",
        provider=AgentProvider.CODEX,
    )
    gateway_image = _trusted_image(
        tmp_path,
        label="codex-project-gateway",
        content_character="c",
    )
    bundle = build_declared_gateway_bundle(
        identity=identity,
        image_ref=gateway_image.image_reference,
        agent_network_name="profile-agent-network",
        egress_network_name="profile-egress-network",
        deployment_container_name="profile-gateway-container",
        model_network_alias="model",
        oauth_network_alias="oauth",
    )
    values = {
        "coding_agent_id": "codex",
        "provider": AgentProvider.CODEX,
        "gateway_image": gateway_image,
        "sidecar_program": GatewaySidecarProgram(
            node_executable=PurePosixPath("/usr/local/bin/node"),
            server_source=source,
            server_source_sha256=__import__("hashlib").sha256(source.encode()).hexdigest(),
        ),
        "model_runtime": ModelRuntimeDeclaration(
            requested_model_id="gpt-5.6-sol",
            resolved_model_id="gpt-5.6-sol",
            model_request_parameters=(),
        ),
        "attempt_gateway_policy": build_subscription_attempt_gateway_policy(
            policy_id="codex-subscription-attempt-policy-v1",
            gateway_bundle=bundle,
            model_max_provider_requests_per_attempt=100,
            model_max_concurrent_provider_requests=4,
            model_max_provider_requests_per_window=20,
            model_rate_window_seconds=60,
            oauth_max_provider_requests_per_attempt=20,
            oauth_max_concurrent_provider_requests=2,
            oauth_max_provider_requests_per_window=10,
            oauth_rate_window_seconds=60,
        ),
        "oauth_bootstrap_gateway_policy": OAuthBootstrapGatewayPolicy(
            policy_id="codex-oauth-bootstrap-policy-v1",
            allowed_oauth_routes=bundle.oauth.allowed_routes,
            max_provider_requests=20,
            max_concurrent_provider_requests=2,
            rate=FixedWindowRatePolicy(
                max_provider_requests=10,
                window_seconds=60,
                window_origin=RateWindowOrigin.BOOTSTRAP_ACTIVATION,
            ),
            work_timeout_seconds=300,
            close_timeout_seconds=30,
        ),
        "model_gateway_contract": RuntimeContractPin(
            "openai-model-gateway-v1",
            "1" * 64,
        ),
        "oauth_gateway_contract": RuntimeContractPin(
            "openai-oauth-gateway-v1",
            "2" * 64,
        ),
        "credential_materialization_profile": RuntimeContractPin(
            "temporary-profile",
            "3" * 64,
        ),
        "requested_scopes": ("openid",),
        "bootstrap_method": CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED,
        "profile_contract_id": "codex-temporary-gateway-profile-v1",
    }
    return ProductionGatewayProfile(
        **values,
        profile_content_sha256=production_gateway_profile_content_sha256(**values),
    )


class _DockerLifecycleRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def __call__(
        self,
        arguments: tuple[str, ...],
        _timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(arguments)
        if arguments[1:3] == ("volume", "create"):
            return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
        if arguments[1] == "create":
            return subprocess.CompletedProcess(arguments, 0, "created\n", "")
        if arguments[1] == "start":
            return subprocess.CompletedProcess(arguments, 0, "started\n", "")
        if arguments[1] == "exec":
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if arguments[1] in {"pause", "unpause"}:
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if arguments[1:3] == ("rm", "-f"):
            return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
        if arguments[1:4] == ("volume", "rm", "--force"):
            return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
        if arguments[1:3] == ("volume", "inspect"):
            return subprocess.CompletedProcess(arguments, 1, "", "no such volume")
        raise AssertionError(arguments)


def _resolved_policies() -> ResolvedPolicies:
    attempt = AttemptPolicy(1, 5)
    deadlines = PhaseDeadlinePolicy(2, 2, 2, 4, 2, 2, 2, 2)
    return ResolvedPolicies(
        attempt,
        deadlines,
        FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        attempt,
        deadlines,
        PolicySource.SUITE_CANONICAL,
        True,
        True,
    )


def _codex_auth_json() -> bytes:
    return json.dumps(
        {
            "OPENAI_API_KEY": None,
            "auth_mode": "chatgpt",
            "last_refresh": "2026-07-18T00:00:00Z",
            "tokens": {
                "access_token": "synthetic-access-token-000001",
                "account_id": "synthetic-account-000001",
                "id_token": "synthetic-id-token-00000001",
                "refresh_token": "synthetic-refresh-token-000001",
            },
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _codex_scanned_values() -> tuple[bytes, ...]:
    return (
        b"synthetic-access-token-000001",
        b"synthetic-account-000001",
        b"synthetic-id-token-00000001",
        b"synthetic-refresh-token-000001",
    )


def _wire(values: tuple[bytes, ...]) -> bytes:
    result = bytearray(_SECRET_WIRE_HEADER)
    result.extend(struct.pack(">H", len(values)))
    for value in values:
        result.extend(struct.pack(">I", len(value)))
        result.extend(value)
    return bytes(result)


def _capture(*, stdout: bytes = b"") -> DockerOAuthProcessCapture:
    return DockerOAuthProcessCapture(
        returncode=0,
        stdout=bytearray(stdout),
        stderr=bytearray(),
        process_reaped=True,
    )
