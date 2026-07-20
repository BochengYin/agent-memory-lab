"""Codex project enrollment with provider output confined to the Agent container."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Mapping
from pathlib import PurePosixPath

from agent_memory_lab.authentication import (
    AgentProvider,
    DestroyableCredentialSecretOwner,
    PreRelayTransientSecretRegistrar,
)
from agent_memory_lab.authentication.official_oauth import (
    DockerOfficialOAuthRequest,
    OAuthBootstrapInteractionUnavailable,
    OfficialOAuthUserInteraction,
)
from agent_memory_lab.execution.bounded_subprocess import run_bounded_subprocess
from agent_memory_lab.implementations.execution.official_oauth import (
    OFFICIAL_OAUTH_LOGIN_COMPLETION_RESERVE_SECONDS,
    OFFICIAL_OAUTH_USER_INTERACTION_CLEANUP_RESERVE_SECONDS,
    DockerOAuthProcessCapture,
    DockerOAuthProcessRunner,
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    OfficialOAuthOperatorDiagnosticKind,
    SubprocessDockerOAuthProcessRunner,
)
from tools.feasibility_checks._support.codex_container_device_authorization import (
    build_container_local_codex_device_authorization_relay_arguments,
)
from tools.feasibility_checks._support.container_credential_store import (
    PRODUCTION_CONTAINER_CREDENTIAL_STORE,
    ContainerCredentialStoreAction,
)
from tools.feasibility_checks._support.device_authorization_bootstrap import (
    CONTAINER_LOCAL_BOOTSTRAP_CLEANUP_RESERVE_SECONDS,
    DeviceAuthorizationBootstrapFailureKind,
    DeviceAuthorizationPrompt,
    run_absolute_deadline_container_local_device_authorization_bootstrap,
)

_DOCKER_ENVIRONMENT_NAMES = frozenset({"DOCKER_CONFIG", "HOME", "PATH"})
_INITIALIZER_OUTPUT = '{"initialized":true}'
_INITIALIZER_OUTPUT_LIMIT_BYTES = 4 * 1024
_CLIENT_NAME = "agent-memory-lab"
_CLIENT_TITLE = "Agent Memory Lab"
_CONTAINER_RELAY_COMPLETION_RESERVE_SECONDS = 10.0
_CONTAINER_MONOTONIC_SAMPLE_PROGRAM = "process.stdout.write(process.hrtime.bigint().toString())"
_CONTAINER_MONOTONIC_SAMPLE_OUTPUT_LIMIT_BYTES = 24
_CANONICAL_CONTAINER_MONOTONIC_NANOSECONDS = re.compile(r"[1-9][0-9]{0,23}")
_NANOSECONDS_PER_SECOND = 1_000_000_000
_CONTAINER_RELAY_COMPLETION_RESERVE_NANOSECONDS = math.floor(
    _CONTAINER_RELAY_COMPLETION_RESERVE_SECONDS * _NANOSECONDS_PER_SECOND
)


class ContainerLocalCodexOfficialOAuthProcessRunner(DockerOAuthProcessRunner):
    """Run only Codex login through the container-local parser and output scanner."""

    def __init__(
        self,
        *,
        environment_allowlist: Mapping[str, str],
        delegate: DockerOAuthProcessRunner | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            not isinstance(environment_allowlist, Mapping)
            or frozenset(environment_allowlist) != _DOCKER_ENVIRONMENT_NAMES
            or any(
                type(name) is not str or type(value) is not str or not value or "\x00" in value
                for name, value in environment_allowlist.items()
            )
            or not PurePosixPath(environment_allowlist["HOME"]).is_absolute()
            or not PurePosixPath(environment_allowlist["DOCKER_CONFIG"]).is_absolute()
        ):
            raise ValueError(
                "environment_allowlist must be the isolated Docker PATH/HOME/DOCKER_CONFIG"
            )
        if delegate is not None and not all(
            callable(getattr(delegate, name, None))
            for name in ("prepare_store", "run_official_login", "read_credentials")
        ):
            raise TypeError("delegate must implement DockerOAuthProcessRunner")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        self._environment_allowlist = dict(environment_allowlist)
        self._delegate = delegate or SubprocessDockerOAuthProcessRunner()
        self._monotonic_clock = monotonic_clock

    def prepare_store(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
    ) -> DockerOAuthProcessCapture:
        if request.provider is not AgentProvider.CODEX:
            return self._delegate.prepare_store(
                docker_executable=docker_executable,
                request=request,
            )
        initialize = PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
            ContainerCredentialStoreAction.INITIALIZE
        )
        try:
            operation_deadline_monotonic, timeout_seconds = self._operation_budget(request)
            result = run_bounded_subprocess(
                arguments=(
                    str(docker_executable),
                    "exec",
                    "--user",
                    str(initialize.run_as_uid),
                    request.target.agent_container_id,
                    *initialize.arguments,
                ),
                timeout_seconds=timeout_seconds,
                absolute_deadline_monotonic=operation_deadline_monotonic,
                termination_timeout_seconds=min(2.0, max(0.1, timeout_seconds / 10.0)),
                output_limit_bytes=_INITIALIZER_OUTPUT_LIMIT_BYTES,
                environment=self._environment_allowlist,
            )
            if (
                result.returncode != 0
                or result.stdout != _INITIALIZER_OUTPUT
                or result.stderr
                or result.output_evidence.lifecycle_proven is not True
            ):
                raise ValueError
        except BaseException:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED
            ) from None
        return _empty_success_capture()

    def run_official_login(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
        interaction: OfficialOAuthUserInteraction,
        transient_secret_registrar: PreRelayTransientSecretRegistrar,
    ) -> DockerOAuthProcessCapture:
        if request.provider is not AgentProvider.CODEX:
            return self._delegate.run_official_login(
                docker_executable=docker_executable,
                request=request,
                interaction=interaction,
                transient_secret_registrar=transient_secret_registrar,
            )
        if type(transient_secret_registrar) is not PreRelayTransientSecretRegistrar:
            raise TypeError("transient_secret_registrar must be a PreRelayTransientSecretRegistrar")
        try:
            operation_deadline_monotonic, operation_timeout_seconds = self._operation_budget(
                request
            )
            if operation_timeout_seconds <= _CONTAINER_RELAY_COMPLETION_RESERVE_SECONDS:
                raise ValueError
            (
                provider_deadline_monotonic_nanoseconds,
                completion_deadline_monotonic_nanoseconds,
                calibration_round_trip_seconds,
            ) = self._calibrate_container_monotonic_deadline(
                docker_executable=docker_executable,
                request=request,
                operation_deadline_monotonic=operation_deadline_monotonic,
            )
        except BaseException:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
            ) from None
        scanner = PRODUCTION_CONTAINER_CREDENTIAL_STORE.command(
            ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT
        )
        environment_arguments = tuple(
            item
            for name, value in request.container_environment
            for item in ("--env", f"{name}={value}")
        )
        challenge_parsed = False
        transient_registered = False
        prompt_presented = False
        challenge_failed = False
        registration_failed = False
        interaction_failed = False

        def present_registered_prompt(prompt: DeviceAuthorizationPrompt) -> None:
            nonlocal challenge_parsed
            nonlocal transient_registered
            nonlocal prompt_presented
            nonlocal challenge_failed
            nonlocal registration_failed
            nonlocal interaction_failed
            if prompt.login_id is None:
                challenge_failed = True
                raise RuntimeError("canonical Codex login id was not relayed")
            challenge_parsed = True
            login_id = bytearray(prompt.login_id, "ascii")
            user_code = bytearray(prompt.user_code, "ascii")
            owner: DestroyableCredentialSecretOwner | None = None
            try:
                owner = DestroyableCredentialSecretOwner((login_id, user_code))
                try:
                    registered_count = transient_secret_registrar.register(owner=owner)
                except BaseException:
                    registration_failed = True
                    raise
                if registered_count != 2:
                    registration_failed = True
                    raise RuntimeError("transient device prompt registration failed")
                transient_registered = True
            finally:
                if owner is not None:
                    owner.destroy()
                else:
                    login_id[:] = b"\x00" * len(login_id)
                    user_code[:] = b"\x00" * len(user_code)
            try:
                interaction_timeout_seconds = self._interaction_timeout_seconds(
                    request,
                    calibration_round_trip_seconds=calibration_round_trip_seconds,
                )
            except BaseException:
                challenge_failed = True
                raise
            try:
                accepted = interaction.present_codex_device_code(
                    verification_url=prompt.verification_url,
                    user_code=prompt.user_code,
                    timeout_seconds=interaction_timeout_seconds,
                )
            except BaseException:
                interaction_failed = True
                raise
            if accepted is not True:
                interaction_failed = True
                raise OAuthBootstrapInteractionUnavailable(
                    "Codex official device code was not accepted"
                )
            prompt_presented = True

        try:
            relay_arguments = build_container_local_codex_device_authorization_relay_arguments(
                expected_user_agent=request.expected_codex_app_server_user_agent or "",
                expected_codex_home=str(request.credential_file_path.parent),
                provider_arguments=request.official_cli_arguments,
                scanner_command=scanner,
                provider_uid=request.agent_uid,
                provider_gid=request.agent_gid,
                timeout_seconds=None,
                absolute_provider_deadline_monotonic_nanoseconds=(
                    provider_deadline_monotonic_nanoseconds
                ),
                absolute_completion_deadline_monotonic_nanoseconds=(
                    completion_deadline_monotonic_nanoseconds
                ),
                client_name=_CLIENT_NAME,
                client_title=_CLIENT_TITLE,
                relay_login_id=True,
            )
            result = run_absolute_deadline_container_local_device_authorization_bootstrap(
                arguments=(
                    str(docker_executable),
                    "exec",
                    "--user",
                    str(scanner.run_as_uid),
                    *environment_arguments,
                    request.target.agent_container_id,
                    *relay_arguments,
                ),
                environment_allowlist=self._environment_allowlist,
                absolute_deadline_monotonic=operation_deadline_monotonic,
                on_prompt=present_registered_prompt,
                require_login_id=True,
            )
        except BaseException:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
            ) from None
        if challenge_failed or registration_failed:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
            )
        if interaction_failed:
            raise OAuthBootstrapInteractionUnavailable(
                "Codex official device-code interaction failed"
            )
        if result.succeeded:
            if not (challenge_parsed and transient_registered and prompt_presented):
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
                )
            return _empty_success_capture()
        if result.failure is None:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
                if not prompt_presented
                else OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
            )
        failure_kind = result.failure.kind
        if failure_kind is DeviceAuthorizationBootstrapFailureKind.PROMPT_DELIVERY_FAILED:
            raise OAuthBootstrapInteractionUnavailable(
                "Codex official device-code interaction failed"
            )
        if not prompt_presented:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
            )
        diagnostic = {
            DeviceAuthorizationBootstrapFailureKind.PROCESS_FAILED: (
                OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO
            ),
            DeviceAuthorizationBootstrapFailureKind.OUTPUT_INVALID: (
                OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_SHAPE_REJECTED
            ),
            DeviceAuthorizationBootstrapFailureKind.OUTPUT_LIMIT_EXCEEDED: (
                OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_SHAPE_REJECTED
            ),
            DeviceAuthorizationBootstrapFailureKind.TIMEOUT: (
                OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
            ),
            DeviceAuthorizationBootstrapFailureKind.PROCESS_DRAIN_FAILED: (
                OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
            ),
            DeviceAuthorizationBootstrapFailureKind.PROCESS_START_FAILED: (
                OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
            ),
            DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT: None,
        }.get(failure_kind)
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
            operator_diagnostic_kind=diagnostic,
        )

    def read_credentials(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
    ) -> DockerOAuthProcessCapture:
        return self._delegate.read_credentials(
            docker_executable=docker_executable,
            request=request,
        )

    def _operation_timeout_seconds(self, request: DockerOfficialOAuthRequest) -> float:
        return self._operation_budget(request)[1]

    def _calibrate_container_monotonic_deadline(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
        operation_deadline_monotonic: float,
    ) -> tuple[str, str, float]:
        before = self._monotonic_now()
        timeout_seconds = operation_deadline_monotonic - before
        if timeout_seconds <= _CONTAINER_RELAY_COMPLETION_RESERVE_SECONDS:
            raise ValueError
        sample = run_bounded_subprocess(
            arguments=(
                str(docker_executable),
                "exec",
                "--user",
                str(request.agent_uid),
                request.target.agent_container_id,
                "node",
                "-e",
                _CONTAINER_MONOTONIC_SAMPLE_PROGRAM,
            ),
            timeout_seconds=timeout_seconds,
            absolute_deadline_monotonic=operation_deadline_monotonic,
            termination_timeout_seconds=CONTAINER_LOCAL_BOOTSTRAP_CLEANUP_RESERVE_SECONDS,
            output_limit_bytes=_CONTAINER_MONOTONIC_SAMPLE_OUTPUT_LIMIT_BYTES,
            environment=self._environment_allowlist,
        )
        if (
            sample.returncode != 0
            or sample.stderr
            or sample.output_evidence.lifecycle_proven is not True
            or _CANONICAL_CONTAINER_MONOTONIC_NANOSECONDS.fullmatch(sample.stdout) is None
        ):
            raise ValueError
        sampled_monotonic_nanoseconds = int(sample.stdout)
        after = self._monotonic_now()
        round_trip_seconds = after - before
        completion_budget_seconds = operation_deadline_monotonic - after
        if (
            not math.isfinite(round_trip_seconds)
            or round_trip_seconds < 0
            or not math.isfinite(completion_budget_seconds)
            or completion_budget_seconds <= _CONTAINER_RELAY_COMPLETION_RESERVE_SECONDS
        ):
            raise ValueError
        completion_budget_nanoseconds = math.floor(
            completion_budget_seconds * _NANOSECONDS_PER_SECOND
        )
        if completion_budget_nanoseconds <= _CONTAINER_RELAY_COMPLETION_RESERVE_NANOSECONDS:
            raise ValueError
        completion_deadline = sampled_monotonic_nanoseconds + completion_budget_nanoseconds
        provider_deadline = completion_deadline - _CONTAINER_RELAY_COMPLETION_RESERVE_NANOSECONDS
        provider_deadline_text = str(provider_deadline)
        completion_deadline_text = str(completion_deadline)
        if (
            _CANONICAL_CONTAINER_MONOTONIC_NANOSECONDS.fullmatch(provider_deadline_text) is None
            or _CANONICAL_CONTAINER_MONOTONIC_NANOSECONDS.fullmatch(completion_deadline_text)
            is None
        ):
            raise ValueError
        return (
            provider_deadline_text,
            completion_deadline_text,
            round_trip_seconds,
        )

    def _monotonic_now(self) -> float:
        now = self._monotonic_clock()
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
            )
        return float(now)

    def _operation_budget(
        self,
        request: DockerOfficialOAuthRequest,
    ) -> tuple[float, float]:
        now = self._monotonic_now()
        operation_deadline_monotonic = (
            request.absolute_work_deadline_monotonic
            - CONTAINER_LOCAL_BOOTSTRAP_CLEANUP_RESERVE_SECONDS
        )
        timeout_seconds = operation_deadline_monotonic - now
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0.1:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
            )
        return operation_deadline_monotonic, timeout_seconds

    def _interaction_timeout_seconds(
        self,
        request: DockerOfficialOAuthRequest,
        *,
        calibration_round_trip_seconds: float,
    ) -> float:
        remaining = (
            self._operation_timeout_seconds(request)
            - _CONTAINER_RELAY_COMPLETION_RESERVE_SECONDS
            - OFFICIAL_OAUTH_LOGIN_COMPLETION_RESERVE_SECONDS
            - OFFICIAL_OAUTH_USER_INTERACTION_CLEANUP_RESERVE_SECONDS
            - calibration_round_trip_seconds
        )
        if not math.isfinite(remaining) or remaining <= 0:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
            )
        return remaining


def _empty_success_capture() -> DockerOAuthProcessCapture:
    return DockerOAuthProcessCapture(
        returncode=0,
        stdout=bytearray(),
        stderr=bytearray(),
        process_reaped=True,
    )
