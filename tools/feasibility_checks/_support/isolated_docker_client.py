"""Docker CLI access without inheriting host client credentials or configuration."""

from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
Clock = Callable[[], float]
Sleeper = Callable[[float], None]
DOCKER_COMMAND_TIMEOUT_SECONDS = 15.0
DOCKER_TERMINATION_TIMEOUT_SECONDS = 0.25
AMBIGUOUS_CREATE_RECONCILIATION_SECONDS = 2 * DOCKER_COMMAND_TIMEOUT_SECONDS
CONTAINER_REMOVAL_ATTEMPTS = 2
NETWORK_REMOVAL_ATTEMPTS = 2


@dataclass(frozen=True)
class ResolvedDockerImage:
    content_id: str
    platform: str


@dataclass(frozen=True)
class ExpectedContainerIdentity:
    name: str
    image_content_id: str
    ownership_label_key: str
    ownership_label_value: str


@dataclass(frozen=True)
class ExpectedNetworkIdentity:
    name: str
    driver: str
    internal: bool
    ownership_label_key: str
    ownership_label_value: str


class IsolatedDockerClient:
    """Run a small Docker command set with isolated client state and fail-closed proofs."""

    def __init__(
        self,
        client_root: Path,
        *,
        runner: CommandRunner | None = None,
        clock: Clock | None = None,
        sleeper: Sleeper | None = None,
        docker_executable: str = "docker",
        ambiguous_create_reconciliation_seconds: float = (AMBIGUOUS_CREATE_RECONCILIATION_SECONDS),
    ) -> None:
        if not isinstance(client_root, Path):
            raise TypeError("client_root must be a Path")
        if ambiguous_create_reconciliation_seconds < 0:
            raise ValueError("ambiguous_create_reconciliation_seconds cannot be negative")
        if (
            not isinstance(docker_executable, str)
            or not docker_executable
            or "\x00" in docker_executable
            or (docker_executable != "docker" and not Path(docker_executable).is_absolute())
        ):
            raise ValueError("docker_executable must be 'docker' or one absolute path")
        self._runner = runner
        self._clock = clock or time.monotonic
        self._sleeper = sleeper or time.sleep
        self._ambiguous_create_reconciliation_seconds = ambiguous_create_reconciliation_seconds
        self._docker_executable = docker_executable
        home = client_root / "home"
        docker_config = client_root / "docker-config"
        home.mkdir(parents=True, mode=0o700, exist_ok=True)
        docker_config.mkdir(parents=True, mode=0o700, exist_ok=True)
        home.chmod(0o700)
        docker_config.chmod(0o700)
        self._environment = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(home),
            "DOCKER_CONFIG": str(docker_config),
        }

    def run(
        self,
        *arguments: str,
        check: bool = True,
        timeout_seconds: float = DOCKER_COMMAND_TIMEOUT_SECONDS,
        absolute_deadline_monotonic: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or timeout_seconds > 300
        ):
            raise ValueError("timeout_seconds must be greater than zero and at most 300")
        command = [self._docker_executable, *arguments]
        deadline = _optional_absolute_deadline(absolute_deadline_monotonic)
        effective_timeout = float(timeout_seconds)
        if deadline is not None:
            remaining = deadline - self._read_clock()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout=0)
            effective_timeout = min(effective_timeout, remaining)
        if self._runner is None:
            completed = self._run_default(
                command,
                check=check,
                timeout_seconds=effective_timeout,
                absolute_deadline_monotonic=deadline,
            )
        else:
            completed = self._runner(
                command,
                check=check,
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                env=self._environment,
            )
        if deadline is not None and self._read_clock() >= deadline:
            raise subprocess.TimeoutExpired(
                command,
                timeout=effective_timeout,
                output=completed.stdout,
                stderr=completed.stderr,
            )
        return completed

    def _run_default(
        self,
        command: list[str],
        *,
        check: bool,
        timeout_seconds: float,
        absolute_deadline_monotonic: float | None,
    ) -> subprocess.CompletedProcess[str]:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
            env=self._environment,
        )
        wait_timeout = timeout_seconds
        if absolute_deadline_monotonic is not None:
            work_deadline_monotonic = (
                absolute_deadline_monotonic - DOCKER_TERMINATION_TIMEOUT_SECONDS
            )
            wait_timeout = work_deadline_monotonic - self._read_clock()
            if wait_timeout <= 0:
                stdout, stderr = _terminate_process_group_and_collect(process)
                raise subprocess.TimeoutExpired(
                    command,
                    timeout=timeout_seconds,
                    output=stdout,
                    stderr=stderr,
                )
        try:
            stdout, stderr = process.communicate(timeout=wait_timeout)
        except subprocess.TimeoutExpired as error:
            stdout, stderr = _terminate_process_group_and_collect(process)
            error.output = stdout
            error.stderr = stderr
            raise
        completed = subprocess.CompletedProcess(
            command,
            process.returncode,
            stdout,
            stderr,
        )
        if check:
            completed.check_returncode()
        return completed

    def subprocess_environment(self) -> dict[str, str]:
        """Return a copy of the same credential-free environment used by ``run``."""

        return dict(self._environment)

    @property
    def executable(self) -> str:
        return self._docker_executable

    def resolve_local_image(self, image: str) -> ResolvedDockerImage | None:
        inspection = self.run(
            "image",
            "inspect",
            "--format",
            "{{.Id}}\t{{.Os}}\t{{.Architecture}}",
            image,
            check=False,
        )
        if inspection.returncode != 0:
            if "no such image" in inspection.stderr.lower():
                return None
            raise RuntimeError("Docker image inspection failed")
        fields = inspection.stdout.rstrip("\r\n").split("\t")
        if len(fields) != 3:
            raise RuntimeError("Docker image inspection returned an invalid descriptor")
        image_content_id, operating_system, architecture = fields
        _require_image_content_id(image_content_id)
        platform_parts = [operating_system, architecture]
        if any(not _is_platform_part(part) for part in platform_parts):
            raise RuntimeError("Docker image inspection returned an invalid platform")
        return ResolvedDockerImage(
            content_id=image_content_id,
            platform="/".join(platform_parts),
        )

    def create_container(self, *arguments: str) -> str:
        if not arguments or arguments[0] != "create":
            raise ValueError("container creation arguments must start with create")
        creation = self.run(*arguments)
        container_id = creation.stdout.strip()
        _require_container_id(container_id)
        return container_id

    def force_remove_container(
        self,
        container_id: str | None,
        *,
        fallback_identity: ExpectedContainerIdentity | None = None,
        absolute_deadline_monotonic: float | None = None,
    ) -> bool:
        deadline = _optional_absolute_deadline(absolute_deadline_monotonic)
        if container_id is None:
            if fallback_identity is None:
                raise ValueError("fallback_identity is required when the container id is unknown")
            return self._reconcile_ambiguous_create(
                fallback_identity,
                absolute_deadline_monotonic=deadline,
            )

        _require_container_id(container_id)
        for _ in range(CONTAINER_REMOVAL_ATTEMPTS):
            command_timeout = self._remaining_command_timeout(deadline)
            if command_timeout is None:
                return False
            with suppress(subprocess.TimeoutExpired):
                self.run(
                    "rm",
                    "--force",
                    container_id,
                    check=False,
                    timeout_seconds=command_timeout,
                    absolute_deadline_monotonic=deadline,
                )
            command_timeout = self._remaining_command_timeout(deadline)
            if command_timeout is None:
                return False
            try:
                remaining = self.run(
                    "ps",
                    "--all",
                    "--quiet",
                    "--no-trunc",
                    "--filter",
                    f"id={container_id}",
                    timeout_seconds=command_timeout,
                    absolute_deadline_monotonic=deadline,
                )
            except subprocess.TimeoutExpired:
                continue
            if not remaining.stdout.strip():
                return self._remaining_command_timeout(deadline) is not None
        return False

    def force_remove_network(
        self,
        network_id: str | None,
        *,
        fallback_identity: ExpectedNetworkIdentity | None = None,
    ) -> bool:
        if network_id is None:
            if fallback_identity is None:
                raise ValueError("fallback_identity is required when the network id is unknown")
            return self._reconcile_ambiguous_network_create(fallback_identity)

        _require_network_id(network_id)
        for _ in range(NETWORK_REMOVAL_ATTEMPTS):
            with suppress(subprocess.TimeoutExpired):
                self.run("network", "rm", network_id, check=False)
            try:
                inspection = self.run(
                    "network",
                    "inspect",
                    network_id,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                continue
            if _is_network_not_found(inspection, expected_reference=network_id):
                return True
            if inspection.returncode != 0:
                raise RuntimeError("Docker network absence inspection failed")
        return False

    def _reconcile_ambiguous_create(
        self,
        expected: ExpectedContainerIdentity,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> bool:
        _require_container_name(expected.name)
        _require_image_content_id(expected.image_content_id)
        reconciliation_deadline = self._clock() + self._ambiguous_create_reconciliation_seconds
        deadline_end_absence_observations = 0
        while True:
            command_timeout = self._remaining_command_timeout(absolute_deadline_monotonic)
            if command_timeout is None:
                return False
            try:
                inspection = self.run(
                    "container",
                    "inspect",
                    expected.name,
                    check=False,
                    timeout_seconds=command_timeout,
                    absolute_deadline_monotonic=absolute_deadline_monotonic,
                )
            except subprocess.TimeoutExpired as error:
                if self._clock() >= reconciliation_deadline:
                    raise RuntimeError(
                        "Docker ambiguous-create reconciliation timed out"
                    ) from error
                if not self._sleep_before_parent_deadline(absolute_deadline_monotonic):
                    return False
                continue
            if inspection.returncode == 0:
                container_id = _require_matching_container(inspection.stdout, expected)
                return self.force_remove_container(
                    container_id,
                    absolute_deadline_monotonic=absolute_deadline_monotonic,
                )
            if not _is_container_not_found(
                inspection,
                expected_reference=expected.name,
            ):
                raise RuntimeError("Docker named-container inspection failed")
            if self._remaining_command_timeout(absolute_deadline_monotonic) is None:
                return False
            if self._clock() >= reconciliation_deadline:
                deadline_end_absence_observations += 1
                if deadline_end_absence_observations >= 2:
                    return True
            if not self._sleep_before_parent_deadline(absolute_deadline_monotonic):
                return False

    def _remaining_command_timeout(
        self,
        absolute_deadline_monotonic: float | None,
    ) -> float | None:
        if absolute_deadline_monotonic is None:
            return DOCKER_COMMAND_TIMEOUT_SECONDS
        remaining = absolute_deadline_monotonic - self._read_clock()
        if remaining <= 0:
            return None
        return min(DOCKER_COMMAND_TIMEOUT_SECONDS, remaining)

    def _read_clock(self) -> float:
        now = self._clock()
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
            raise ValueError("clock must return a finite number")
        return float(now)

    def _sleep_before_parent_deadline(
        self,
        absolute_deadline_monotonic: float | None,
    ) -> bool:
        if absolute_deadline_monotonic is None:
            self._sleeper(0.05)
            return True
        remaining = self._remaining_command_timeout(absolute_deadline_monotonic)
        if remaining is None:
            return False
        self._sleeper(min(0.05, remaining))
        return self._remaining_command_timeout(absolute_deadline_monotonic) is not None

    def _reconcile_ambiguous_network_create(
        self,
        expected: ExpectedNetworkIdentity,
    ) -> bool:
        _require_network_identity(expected)
        deadline = self._clock() + self._ambiguous_create_reconciliation_seconds
        deadline_end_absence_observations = 0
        while True:
            try:
                inspection = self.run("network", "inspect", expected.name, check=False)
            except subprocess.TimeoutExpired as error:
                if self._clock() >= deadline:
                    raise RuntimeError(
                        "Docker ambiguous network-create reconciliation timed out"
                    ) from error
                self._sleeper(0.05)
                continue
            if inspection.returncode == 0:
                network_id = _require_matching_network(inspection.stdout, expected)
                return self.force_remove_network(network_id)
            if not _is_network_not_found(
                inspection,
                expected_reference=expected.name,
            ):
                raise RuntimeError("Docker named-network inspection failed")
            if self._clock() >= deadline:
                deadline_end_absence_observations += 1
                if deadline_end_absence_observations >= 2:
                    return True
            self._sleeper(0.05)


def _require_image_content_id(value: str) -> None:
    if not value.startswith("sha256:"):
        raise RuntimeError("Docker image content id is not a sha256 identifier")
    _require_hex_digest(value.removeprefix("sha256:"), label="image content id")


def _optional_absolute_deadline(value: float | None) -> float | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("absolute_deadline_monotonic must be positive and finite")
    return float(value)


def _terminate_process_group_and_collect(
    process: subprocess.Popen[str],
) -> tuple[str, str]:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        if process.poll() is None:
            with suppress(ProcessLookupError):
                process.kill()
    try:
        return process.communicate(timeout=DOCKER_TERMINATION_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as error:
        stdout = error.output or ""
        stderr = error.stderr or ""
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=DOCKER_TERMINATION_TIMEOUT_SECONDS)
        return stdout, stderr


def _require_container_id(value: str) -> None:
    if value.startswith("sha256:"):
        raise RuntimeError("Docker container id is not a sha256 identifier")
    _require_hex_digest(value, label="container id")


def _require_network_id(value: str) -> None:
    _require_hex_digest(value, label="network id")


def _require_hex_digest(value: str, *, label: str) -> None:
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise RuntimeError(f"Docker {label} is not a sha256 identifier")


def _require_matching_container(
    raw_inspection: str,
    expected: ExpectedContainerIdentity,
) -> str:
    try:
        decoded = json.loads(raw_inspection)
    except json.JSONDecodeError as error:
        raise RuntimeError("Docker container inspection returned invalid JSON") from error
    if not isinstance(decoded, list) or len(decoded) != 1 or not isinstance(decoded[0], dict):
        raise RuntimeError("Docker container inspection returned an invalid envelope")
    container = decoded[0]
    container_id = container.get("Id")
    if not isinstance(container_id, str):
        raise RuntimeError("Docker container inspection omitted the container id")
    _require_container_id(container_id)
    if container.get("Name") not in {expected.name, f"/{expected.name}"}:
        raise RuntimeError("Docker container name does not match the cleanup owner")
    if container.get("Image") != expected.image_content_id:
        raise RuntimeError("Docker container image does not match the cleanup owner")
    config = container.get("Config")
    labels = config.get("Labels") if isinstance(config, dict) else None
    if not isinstance(labels, dict) or labels.get(expected.ownership_label_key) != (
        expected.ownership_label_value
    ):
        raise RuntimeError("Docker container label does not match the cleanup owner")
    return container_id


def _require_matching_network(
    raw_inspection: str,
    expected: ExpectedNetworkIdentity,
) -> str:
    try:
        decoded = json.loads(raw_inspection)
    except json.JSONDecodeError as error:
        raise RuntimeError("Docker network inspection returned invalid JSON") from error
    if not isinstance(decoded, list) or len(decoded) != 1 or not isinstance(decoded[0], dict):
        raise RuntimeError("Docker network inspection returned an invalid envelope")
    network = decoded[0]
    network_id = network.get("Id")
    if not isinstance(network_id, str):
        raise RuntimeError("Docker network inspection omitted the network id")
    _require_network_id(network_id)
    if network.get("Name") != expected.name:
        raise RuntimeError("Docker network name does not match the cleanup owner")
    if network.get("Driver") != expected.driver:
        raise RuntimeError("Docker network driver does not match the cleanup owner")
    if type(network.get("Internal")) is not bool or network["Internal"] is not expected.internal:
        raise RuntimeError("Docker network internal mode does not match the cleanup owner")
    labels = network.get("Labels")
    if not isinstance(labels, dict) or labels.get(expected.ownership_label_key) != (
        expected.ownership_label_value
    ):
        raise RuntimeError("Docker network label does not match the cleanup owner")
    return network_id


def _is_container_not_found(
    result: subprocess.CompletedProcess[str],
    *,
    expected_reference: str,
) -> bool:
    normalized_reference = expected_reference.lower()
    failure_lines = (
        line.strip().lower() for line in f"{result.stdout}\n{result.stderr}".splitlines()
    )
    return result.returncode != 0 and any(
        line.endswith(f"no such container: {normalized_reference}")
        or line.endswith(f"no such object: {normalized_reference}")
        for line in failure_lines
    )


def _is_network_not_found(
    result: subprocess.CompletedProcess[str],
    *,
    expected_reference: str,
) -> bool:
    normalized_reference = expected_reference.lower()
    failure_lines = (
        line.strip().lower() for line in f"{result.stdout}\n{result.stderr}".splitlines()
    )
    return result.returncode != 0 and any(
        line.endswith(f"no such network: {normalized_reference}")
        or line.endswith(f"network {normalized_reference} not found")
        for line in failure_lines
    )


def _is_platform_part(value: str) -> bool:
    allowed = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
    return bool(value) and all(character in allowed for character in value)


def _require_container_name(name: str) -> None:
    allowed = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
    if not name or not name[0].isalnum() or any(character not in allowed for character in name):
        raise ValueError("Docker container name contains unsupported characters")


def _require_network_identity(expected: ExpectedNetworkIdentity) -> None:
    _require_network_name(expected.name)
    if not _is_platform_part(expected.driver):
        raise ValueError("Docker network driver contains unsupported characters")
    if type(expected.internal) is not bool:
        raise ValueError("Docker network internal mode must be a bool")
    for value, label in (
        (expected.ownership_label_key, "ownership label key"),
        (expected.ownership_label_value, "ownership label value"),
    ):
        if not isinstance(value, str) or not value or "\x00" in value:
            raise ValueError(f"Docker network {label} contains an unsupported value")


def _require_network_name(name: str) -> None:
    allowed = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
    if not name or not name[0].isalnum() or any(character not in allowed for character in name):
        raise ValueError("Docker network name contains unsupported characters")
