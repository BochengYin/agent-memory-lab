"""Docker CLI access without inheriting host client credentials or configuration."""

from __future__ import annotations

import json
import os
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
AMBIGUOUS_CREATE_RECONCILIATION_SECONDS = 2 * DOCKER_COMMAND_TIMEOUT_SECONDS
CONTAINER_REMOVAL_ATTEMPTS = 2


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


class IsolatedDockerClient:
    """Run a small Docker command set with isolated client state and fail-closed proofs."""

    def __init__(
        self,
        client_root: Path,
        *,
        runner: CommandRunner | None = None,
        clock: Clock | None = None,
        sleeper: Sleeper | None = None,
        ambiguous_create_reconciliation_seconds: float = (AMBIGUOUS_CREATE_RECONCILIATION_SECONDS),
    ) -> None:
        if not isinstance(client_root, Path):
            raise TypeError("client_root must be a Path")
        if ambiguous_create_reconciliation_seconds < 0:
            raise ValueError("ambiguous_create_reconciliation_seconds cannot be negative")
        self._runner = runner or subprocess.run
        self._clock = clock or time.monotonic
        self._sleeper = sleeper or time.sleep
        self._ambiguous_create_reconciliation_seconds = ambiguous_create_reconciliation_seconds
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
    ) -> subprocess.CompletedProcess[str]:
        return self._runner(
            ["docker", *arguments],
            check=check,
            capture_output=True,
            text=True,
            timeout=DOCKER_COMMAND_TIMEOUT_SECONDS,
            env=self._environment,
        )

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
    ) -> bool:
        if container_id is None:
            if fallback_identity is None:
                raise ValueError("fallback_identity is required when the container id is unknown")
            return self._reconcile_ambiguous_create(fallback_identity)

        _require_container_id(container_id)
        for _ in range(CONTAINER_REMOVAL_ATTEMPTS):
            with suppress(subprocess.TimeoutExpired):
                self.run("rm", "--force", container_id, check=False)
            try:
                remaining = self.run(
                    "ps",
                    "--all",
                    "--quiet",
                    "--no-trunc",
                    "--filter",
                    f"id={container_id}",
                )
            except subprocess.TimeoutExpired:
                continue
            if not remaining.stdout.strip():
                return True
        return False

    def _reconcile_ambiguous_create(self, expected: ExpectedContainerIdentity) -> bool:
        _require_container_name(expected.name)
        _require_image_content_id(expected.image_content_id)
        deadline = self._clock() + self._ambiguous_create_reconciliation_seconds
        absence_observations = 0
        while True:
            try:
                inspection = self.run("container", "inspect", expected.name, check=False)
            except subprocess.TimeoutExpired as error:
                if self._clock() >= deadline:
                    raise RuntimeError(
                        "Docker ambiguous-create reconciliation timed out"
                    ) from error
                self._sleeper(0.05)
                continue
            if inspection.returncode == 0:
                container_id = _require_matching_container(inspection.stdout, expected)
                return self.force_remove_container(container_id)
            if not _is_container_not_found(inspection):
                raise RuntimeError("Docker named-container inspection failed")
            absence_observations += 1
            if self._clock() >= deadline and absence_observations >= 2:
                return True
            self._sleeper(0.05)


def _require_image_content_id(value: str) -> None:
    if not value.startswith("sha256:"):
        raise RuntimeError("Docker image content id is not a sha256 identifier")
    _require_hex_digest(value.removeprefix("sha256:"), label="image content id")


def _require_container_id(value: str) -> None:
    if value.startswith("sha256:"):
        raise RuntimeError("Docker container id is not a sha256 identifier")
    _require_hex_digest(value, label="container id")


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


def _is_container_not_found(result: subprocess.CompletedProcess[str]) -> bool:
    failure = f"{result.stdout}\n{result.stderr}".lower()
    return "no such container" in failure or "no such object" in failure


def _is_platform_part(value: str) -> bool:
    allowed = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
    return bool(value) and all(character in allowed for character in value)


def _require_container_name(name: str) -> None:
    allowed = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
    if not name or not name[0].isalnum() or any(character not in allowed for character in name):
        raise ValueError("Docker container name contains unsupported characters")
