from __future__ import annotations

import struct
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
    PreRelayTransientSecretRegistrar,
)
from agent_memory_lab.authentication.official_oauth import (
    DockerOfficialOAuthRequest,
    OAuthBootstrapInteractionUnavailable,
    OfficialOAuthBootstrapOperation,
)
from agent_memory_lab.cli.production_runtime import (
    build_production_official_oauth_materialization_contract,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    DockerOAuthProcessCapture,
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    OfficialOAuthOperatorDiagnosticKind,
    SubprocessDockerOfficialOAuthTransport,
)
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)
from tools.feasibility_checks._support.container_credential_store import (
    PRODUCTION_CONTAINER_CREDENTIAL_STORE,
    ContainerCredentialStoreAction,
)
from tools.feasibility_checks._support.container_local_codex_official_oauth import (
    ContainerLocalCodexOfficialOAuthProcessRunner,
)
from tools.feasibility_checks._support.device_authorization_bootstrap import (
    CODEX_DEVICE_AUTHORIZATION_URL,
    DeviceAuthorizationBootstrapFailure,
    DeviceAuthorizationBootstrapFailureKind,
    DeviceAuthorizationBootstrapResult,
    DeviceAuthorizationPrompt,
)

_LOGIN_ID = "123e4567-e89b-12d3-a456-426614174000"


def _secret_wire(values: tuple[bytes, ...]) -> bytearray:
    result = bytearray(b"AML-OAUTH-SECRETS-V1\x00")
    result.extend(struct.pack(">H", len(values)))
    for value in values:
        result.extend(struct.pack(">I", len(value)))
        result.extend(value)
    return result


def _project_prompt() -> DeviceAuthorizationPrompt:
    return DeviceAuthorizationPrompt(
        verification_url=CODEX_DEVICE_AUTHORIZATION_URL,
        user_code="9JU8-2BECM",
        login_id=_LOGIN_ID,
    )


def _codex_request() -> DockerOfficialOAuthRequest:
    identity = CodingTaskGatewayIdentity(
        identity_id="codex-project-enrollment-gateway",
        coding_task_id="codex-project-enrollment-task",
        provider=AgentProvider.CODEX,
    )
    target = ContainerCredentialStoreTarget(
        agent_container_id="a" * 64,
        gateway_identity=identity,
    )
    return DockerOfficialOAuthRequest.for_contract(
        contract=build_production_official_oauth_materialization_contract(AgentProvider.CODEX),
        target=target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=300.0,
    )


class _CredentialReadDelegate:
    def __init__(self) -> None:
        self.prepare_calls = 0
        self.login_calls = 0
        self.read_calls = 0

    def prepare_store(self, **_arguments: object) -> DockerOAuthProcessCapture:
        self.prepare_calls += 1
        raise AssertionError("Codex must use the production container-store initializer")

    def run_official_login(self, **_arguments: object) -> DockerOAuthProcessCapture:
        self.login_calls += 1
        raise AssertionError("Codex must use the container-local scanned relay")

    def read_credentials(self, **_arguments: object) -> DockerOAuthProcessCapture:
        self.read_calls += 1
        return DockerOAuthProcessCapture(
            returncode=0,
            stdout=_secret_wire((b"synthetic-codex-credential-value",)),
            stderr=bytearray(),
            process_reaped=True,
        )


class _RegistrationCheckingInteraction:
    def __init__(
        self,
        secret_filter: RejectingExactValueRunRecordSecretFilter,
    ) -> None:
        self._secret_filter = secret_filter
        self.presented_codes: list[str] = []
        self.presented_timeouts: list[float] = []

    def open_official_url(self, _authorization_url: str) -> bool:
        raise AssertionError("Codex device authorization must not use the Claude URL flow")

    def read_claude_one_time_handoff(
        self,
        _maximum_bytes: int,
        *,
        timeout_seconds: float,
    ) -> bytearray:
        del timeout_seconds
        raise AssertionError("Codex device authorization must not read a Claude handoff")

    def present_codex_device_code(
        self,
        *,
        verification_url: str,
        user_code: str,
        timeout_seconds: float,
    ) -> bool:
        assert verification_url == CODEX_DEVICE_AUTHORIZATION_URL
        assert timeout_seconds > 0
        with pytest.raises(RuntimeError, match="registered secret material"):
            self._secret_filter.filter_text(user_code)
        self.presented_codes.append(user_code)
        self.presented_timeouts.append(timeout_seconds)
        return True


def _successful_initializer_result() -> SimpleNamespace:
    return SimpleNamespace(
        returncode=0,
        stdout='{"initialized":true}',
        stderr="",
        output_evidence=SimpleNamespace(lifecycle_proven=True),
    )


def _install_successful_container_monotonic_sample(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_bounded_subprocess",
        lambda **_arguments: SimpleNamespace(
            returncode=0,
            stdout="3289196218804086",
            stderr="",
            output_evidence=SimpleNamespace(lifecycle_proven=True),
        ),
    )


def test_project_codex_runner_rejects_any_ambient_environment_name() -> None:
    with pytest.raises(ValueError, match="isolated Docker"):
        ContainerLocalCodexOfficialOAuthProcessRunner(
            environment_allowlist={
                "DOCKER_CONFIG": "/private/docker-config",
                "HOME": "/private/home",
                "OPENAI_API_KEY": "must-not-be-inherited",
                "PATH": "/usr/local/bin:/usr/bin:/bin",
            },
            delegate=_CredentialReadDelegate(),
        )


def test_project_codex_runner_uses_exact_calibration_and_preserves_nested_reserves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = _codex_request()
    clock = [100.0]
    delegate = _CredentialReadDelegate()
    bounded_process_calls: list[dict[str, object]] = []
    relay_calls: list[dict[str, object]] = []
    relay_builder_calls: list[dict[str, object]] = []
    prompt = _project_prompt()
    container_monotonic_sample = 3_289_196_218_804_086

    def run_bounded_process(*_arguments: object, **arguments: object) -> SimpleNamespace:
        bounded_process_calls.append(arguments)
        process_arguments = arguments["arguments"]
        assert isinstance(process_arguments, tuple)
        if process_arguments[-3:] == (
            "node",
            "-e",
            "process.stdout.write(process.hrtime.bigint().toString())",
        ):
            clock[0] = 140.0
            return SimpleNamespace(
                returncode=0,
                stdout=str(container_monotonic_sample),
                stderr="",
                output_evidence=SimpleNamespace(lifecycle_proven=True),
            )
        return _successful_initializer_result()

    def run_relay(**arguments: object) -> DeviceAuthorizationBootstrapResult:
        relay_calls.append(arguments)
        clock[0] = 160.0
        arguments["on_prompt"](prompt)  # type: ignore[index,operator]
        return DeviceAuthorizationBootstrapResult(prompt=prompt)

    from tools.feasibility_checks._support import (
        container_local_codex_official_oauth as runner_module,
    )

    real_relay_builder = (
        runner_module.build_container_local_codex_device_authorization_relay_arguments
    )

    def build_relay(**arguments: object) -> tuple[str, ...]:
        relay_builder_calls.append(arguments)
        return real_relay_builder(**arguments)  # type: ignore[arg-type]

    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_bounded_subprocess",
        run_bounded_process,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_absolute_deadline_container_local_device_authorization_bootstrap",
        run_relay,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "build_container_local_codex_device_authorization_relay_arguments",
        build_relay,
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    transport = SubprocessDockerOfficialOAuthTransport(
        docker_executable=PurePosixPath("/usr/local/bin/docker"),
        process_runner=ContainerLocalCodexOfficialOAuthProcessRunner(
            environment_allowlist={
                "DOCKER_CONFIG": "/private/docker-config",
                "HOME": "/private/home",
                "PATH": "/usr/local/bin:/usr/bin:/bin",
            },
            delegate=delegate,
            monotonic_clock=lambda: clock[0],
        ),
    )
    interaction = _RegistrationCheckingInteraction(secret_filter)

    credential_read = transport.bootstrap(
        request=request,
        interaction=interaction,  # type: ignore[arg-type]
        transient_secret_registrar=PreRelayTransientSecretRegistrar(
            secret_filter.credential_secret_registry_capability()
        ),
    )

    credential_read.owner.destroy()
    assert delegate.prepare_calls == 0
    assert delegate.login_calls == 0
    assert delegate.read_calls == 1
    assert interaction.presented_codes == ["9JU8-2BECM"]
    assert interaction.presented_timeouts == [pytest.approx(56.0)]
    with pytest.raises(RuntimeError, match="registered secret material"):
        secret_filter.filter_text(_LOGIN_ID)
    assert len(bounded_process_calls) == 2
    initializer_arguments = bounded_process_calls[0]
    initialize = PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
        ContainerCredentialStoreAction.INITIALIZE
    )
    assert initializer_arguments["arguments"] == (
        "/usr/local/bin/docker",
        "exec",
        "--user",
        str(initialize.run_as_uid),
        request.target.agent_container_id,
        *initialize.arguments,
    )
    assert initializer_arguments["environment"] == {
        "DOCKER_CONFIG": "/private/docker-config",
        "HOME": "/private/home",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
    }
    calibration_arguments = bounded_process_calls[1]
    assert calibration_arguments["arguments"] == (
        "/usr/local/bin/docker",
        "exec",
        "--user",
        str(request.agent_uid),
        request.target.agent_container_id,
        "node",
        "-e",
        "process.stdout.write(process.hrtime.bigint().toString())",
    )
    assert calibration_arguments["timeout_seconds"] == pytest.approx(198.0)
    assert calibration_arguments["absolute_deadline_monotonic"] == pytest.approx(298.0)
    assert calibration_arguments["termination_timeout_seconds"] == pytest.approx(2.0)
    assert calibration_arguments["output_limit_bytes"] == 24
    assert calibration_arguments["environment"] == initializer_arguments["environment"]
    assert len(relay_calls) == 1
    assert len(relay_builder_calls) == 1
    relay_arguments = relay_calls[0]["arguments"]
    assert relay_calls[0]["environment_allowlist"] == initializer_arguments["environment"]
    assert relay_calls[0]["require_login_id"] is True
    assert relay_calls[0]["absolute_deadline_monotonic"] == pytest.approx(298.0)
    assert relay_builder_calls[0]["relay_login_id"] is True
    assert relay_builder_calls[0]["timeout_seconds"] is None
    assert relay_builder_calls[0]["absolute_provider_deadline_monotonic_nanoseconds"] == str(
        container_monotonic_sample + 148_000_000_000
    )
    assert relay_builder_calls[0]["absolute_completion_deadline_monotonic_nanoseconds"] == str(
        container_monotonic_sample + 158_000_000_000
    )
    assert relay_arguments[:5] == (
        "/usr/local/bin/docker",
        "exec",
        "--user",
        "0",
        "--env",
    )
    assert request.target.agent_container_id in relay_arguments
    assert request.official_cli_arguments[0] in relay_arguments[-1]
    assert "agent-memory-lab" in relay_arguments[-1]
    assert "Agent Memory Lab" in relay_arguments[-1]


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr", "lifecycle_proven"),
    (
        (0, "03289196218804086", "", True),
        (0, "3289196218804086\n", "", True),
        (0, "3289196218804086", "fixed-but-forbidden-stderr", True),
        (0, "3289196218804086", "", False),
        (1, "3289196218804086", "", True),
    ),
)
def test_project_codex_runner_fails_closed_on_monotonic_calibration_drift(
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    stdout: str,
    stderr: str,
    lifecycle_proven: bool,
) -> None:
    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_bounded_subprocess",
        lambda **_arguments: SimpleNamespace(
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            output_evidence=SimpleNamespace(lifecycle_proven=lifecycle_proven),
        ),
    )
    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "build_container_local_codex_device_authorization_relay_arguments",
        lambda **_arguments: pytest.fail("invalid calibration must stop before relay build"),
    )
    runner = ContainerLocalCodexOfficialOAuthProcessRunner(
        environment_allowlist={
            "DOCKER_CONFIG": "/private/docker-config",
            "HOME": "/private/home",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        },
        delegate=_CredentialReadDelegate(),
        monotonic_clock=lambda: 100.0,
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=_codex_request(),
            interaction=_RegistrationCheckingInteraction(secret_filter),  # type: ignore[arg-type]
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr"),
    (
        (1, '{"initialized":true}', ""),
        (0, '{"initialized":true}', "fixed-but-forbidden-stderr"),
        (0, '{"initialized":false}', ""),
    ),
)
def test_project_codex_runner_fails_closed_on_initializer_drift(
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    stdout: str,
    stderr: str,
) -> None:
    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_bounded_subprocess",
        lambda **_arguments: SimpleNamespace(
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            output_evidence=SimpleNamespace(lifecycle_proven=True),
        ),
    )
    runner = ContainerLocalCodexOfficialOAuthProcessRunner(
        environment_allowlist={
            "DOCKER_CONFIG": "/private/docker-config",
            "HOME": "/private/home",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        },
        delegate=_CredentialReadDelegate(),
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        runner.prepare_store(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=_codex_request(),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED
    assert "fixed-but-forbidden-stderr" not in repr(raised.value)


def test_project_codex_prepare_store_passes_the_fixed_absolute_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    observed_calls: list[dict[str, object]] = []

    def run_initializer(**arguments: object) -> SimpleNamespace:
        observed_calls.append(arguments)
        clock[0] = 150.0
        return _successful_initializer_result()

    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_bounded_subprocess",
        run_initializer,
    )
    runner = ContainerLocalCodexOfficialOAuthProcessRunner(
        environment_allowlist={
            "DOCKER_CONFIG": "/private/docker-config",
            "HOME": "/private/home",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        },
        delegate=_CredentialReadDelegate(),
        monotonic_clock=lambda: clock[0],
    )

    runner.prepare_store(
        docker_executable=PurePosixPath("/usr/local/bin/docker"),
        request=_codex_request(),
    )

    assert len(observed_calls) == 1
    assert observed_calls[0]["timeout_seconds"] == pytest.approx(198.0)
    assert observed_calls[0]["absolute_deadline_monotonic"] == pytest.approx(298.0)


@pytest.mark.parametrize(
    ("failure_kind", "expected_diagnostic"),
    (
        (
            DeviceAuthorizationBootstrapFailureKind.PROCESS_FAILED,
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO,
        ),
        (
            DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID,
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_SHAPE_REJECTED,
        ),
        (
            DeviceAuthorizationBootstrapFailureKind.TIMEOUT,
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED,
        ),
        (
            DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED,
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED,
        ),
        (DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT, None),
    ),
)
def test_project_codex_runner_maps_post_prompt_failures_without_raw_output(
    monkeypatch: pytest.MonkeyPatch,
    failure_kind: DeviceAuthorizationBootstrapFailureKind,
    expected_diagnostic: OfficialOAuthOperatorDiagnosticKind | None,
) -> None:
    _install_successful_container_monotonic_sample(monkeypatch)
    prompt = _project_prompt()

    def run_relay(**arguments: object) -> DeviceAuthorizationBootstrapResult:
        arguments["on_prompt"](prompt)  # type: ignore[index,operator]
        return DeviceAuthorizationBootstrapResult(
            prompt=None,
            failure=DeviceAuthorizationBootstrapFailure(failure_kind),
        )

    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_absolute_deadline_container_local_device_authorization_bootstrap",
        run_relay,
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    runner = ContainerLocalCodexOfficialOAuthProcessRunner(
        environment_allowlist={
            "DOCKER_CONFIG": "/private/docker-config",
            "HOME": "/private/home",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        },
        delegate=_CredentialReadDelegate(),
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=_codex_request(),
            interaction=_RegistrationCheckingInteraction(secret_filter),  # type: ignore[arg-type]
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
    assert raised.value.operator_diagnostic_kind is expected_diagnostic
    assert "9JU8-2BECM" not in repr(raised.value)


def test_project_codex_runner_maps_pre_prompt_failure_to_challenge_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_successful_container_monotonic_sample(monkeypatch)
    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_absolute_deadline_container_local_device_authorization_bootstrap",
        lambda **_arguments: DeviceAuthorizationBootstrapResult(
            prompt=None,
            failure=DeviceAuthorizationBootstrapFailure(
                DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID
            ),
        ),
    )
    runner = ContainerLocalCodexOfficialOAuthProcessRunner(
        environment_allowlist={
            "DOCKER_CONFIG": "/private/docker-config",
            "HOME": "/private/home",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        },
        delegate=_CredentialReadDelegate(),
        monotonic_clock=lambda: 100.0,
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=_codex_request(),
            interaction=_RegistrationCheckingInteraction(secret_filter),  # type: ignore[arg-type]
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
    assert raised.value.operator_diagnostic_kind is None


def test_project_codex_runner_maps_expired_pre_relay_deadline_to_challenge_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_absolute_deadline_container_local_device_authorization_bootstrap",
        lambda **_arguments: pytest.fail("expired deadline must stop before relay start"),
    )
    runner = ContainerLocalCodexOfficialOAuthProcessRunner(
        environment_allowlist={
            "DOCKER_CONFIG": "/private/docker-config",
            "HOME": "/private/home",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        },
        delegate=_CredentialReadDelegate(),
        monotonic_clock=lambda: 300.0,
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=_codex_request(),
            interaction=_RegistrationCheckingInteraction(secret_filter),  # type: ignore[arg-type]
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
    assert raised.value.operator_diagnostic_kind is None


def test_project_codex_runner_does_not_present_code_when_registration_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_successful_container_monotonic_sample(monkeypatch)
    prompt = _project_prompt()

    def run_relay(**arguments: object) -> DeviceAuthorizationBootstrapResult:
        try:
            arguments["on_prompt"](prompt)  # type: ignore[index,operator]
        except BaseException:
            return DeviceAuthorizationBootstrapResult(
                prompt=None,
                failure=DeviceAuthorizationBootstrapFailure(
                    DeviceAuthorizationBootstrapFailureKind.PROMPT_DELIVERY_FAILED
                ),
            )
        raise AssertionError("registration failure must stop prompt delivery")

    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_absolute_deadline_container_local_device_authorization_bootstrap",
        run_relay,
    )

    class FailingRegistry(RejectingExactValueRunRecordSecretFilter):
        def register_owned_secret_values(self, _secret_values) -> None:
            raise RuntimeError("synthetic registry failure")

    class RejectUnexpectedPresentation:
        def present_codex_device_code(self, **_arguments: object) -> bool:
            raise AssertionError("user code must not be presented")

    registry = FailingRegistry()
    runner = ContainerLocalCodexOfficialOAuthProcessRunner(
        environment_allowlist={
            "DOCKER_CONFIG": "/private/docker-config",
            "HOME": "/private/home",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        },
        delegate=_CredentialReadDelegate(),
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=_codex_request(),
            interaction=RejectUnexpectedPresentation(),  # type: ignore[arg-type]
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                registry.credential_secret_registry_capability()
            ),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE


def test_project_codex_runner_recomputes_ui_budget_when_prompt_is_delayed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_successful_container_monotonic_sample(monkeypatch)
    prompt = _project_prompt()
    clock = [100.0]

    def run_relay(**arguments: object) -> DeviceAuthorizationBootstrapResult:
        clock[0] = 150.0
        arguments["on_prompt"](prompt)  # type: ignore[index,operator]
        return DeviceAuthorizationBootstrapResult(prompt=prompt)

    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_absolute_deadline_container_local_device_authorization_bootstrap",
        run_relay,
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    interaction = _RegistrationCheckingInteraction(secret_filter)
    runner = ContainerLocalCodexOfficialOAuthProcessRunner(
        environment_allowlist={
            "DOCKER_CONFIG": "/private/docker-config",
            "HOME": "/private/home",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        },
        delegate=_CredentialReadDelegate(),
        monotonic_clock=lambda: clock[0],
    )

    runner.run_official_login(
        docker_executable=PurePosixPath("/usr/local/bin/docker"),
        request=_codex_request(),
        interaction=interaction,  # type: ignore[arg-type]
        transient_secret_registrar=PreRelayTransientSecretRegistrar(
            secret_filter.credential_secret_registry_capability()
        ),
    )

    assert interaction.presented_timeouts == [pytest.approx(106.0)]


def test_project_codex_runner_maps_ui_rejection_to_interaction_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_successful_container_monotonic_sample(monkeypatch)
    prompt = _project_prompt()

    def run_relay(**arguments: object) -> DeviceAuthorizationBootstrapResult:
        try:
            arguments["on_prompt"](prompt)  # type: ignore[index,operator]
        except BaseException:
            return DeviceAuthorizationBootstrapResult(
                prompt=None,
                failure=DeviceAuthorizationBootstrapFailure(
                    DeviceAuthorizationBootstrapFailureKind.PROMPT_DELIVERY_FAILED
                ),
            )
        raise AssertionError("UI rejection must stop prompt delivery")

    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_absolute_deadline_container_local_device_authorization_bootstrap",
        run_relay,
    )

    class RejectingInteraction:
        def present_codex_device_code(self, **_arguments: object) -> bool:
            return False

    secret_filter = RejectingExactValueRunRecordSecretFilter()
    runner = ContainerLocalCodexOfficialOAuthProcessRunner(
        environment_allowlist={
            "DOCKER_CONFIG": "/private/docker-config",
            "HOME": "/private/home",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        },
        delegate=_CredentialReadDelegate(),
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OAuthBootstrapInteractionUnavailable):
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=_codex_request(),
            interaction=RejectingInteraction(),  # type: ignore[arg-type]
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
        )


def test_project_codex_runner_maps_relay_builder_failure_to_challenge_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_successful_container_monotonic_sample(monkeypatch)

    def fail_builder(**_arguments: object) -> tuple[str, ...]:
        raise RuntimeError("synthetic builder failure")

    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "build_container_local_codex_device_authorization_relay_arguments",
        fail_builder,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks._support.container_local_codex_official_oauth."
        "run_absolute_deadline_container_local_device_authorization_bootstrap",
        lambda **_arguments: pytest.fail("builder failure must stop before relay start"),
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    runner = ContainerLocalCodexOfficialOAuthProcessRunner(
        environment_allowlist={
            "DOCKER_CONFIG": "/private/docker-config",
            "HOME": "/private/home",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        },
        delegate=_CredentialReadDelegate(),
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=_codex_request(),
            interaction=_RegistrationCheckingInteraction(secret_filter),  # type: ignore[arg-type]
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
