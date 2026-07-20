"""Secret-free inspection verdicts for credential-bearing feasibility output."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from tools.feasibility_checks._support.credential_sandbox import CredentialMaterial


@dataclass(frozen=True)
class SensitiveOutputInspection:
    """A fixed-shape verdict that never carries inspected or credential bytes."""

    inspection_completed: bool
    secret_exposure_detected: bool

    def __post_init__(self) -> None:
        if type(self.inspection_completed) is not bool:
            raise ValueError("inspection_completed must be a bool")
        if type(self.secret_exposure_detected) is not bool:
            raise ValueError("secret_exposure_detected must be a bool")
        if not self.inspection_completed and not self.secret_exposure_detected:
            raise ValueError("an incomplete inspection must fail closed")


class SensitiveOutputInspector(Protocol):
    """Inspect bounded provider streams without returning credential material."""

    def inspect(self, *, stdout: bytes, stderr: bytes) -> SensitiveOutputInspection:
        """Return only a fixed-shape exposure verdict."""


class CredentialMaterialSensitiveOutputInspector:
    """Inspect output against one already-authorized file-backed credential."""

    def __init__(self, material: CredentialMaterial) -> None:
        if not isinstance(material, CredentialMaterial):
            raise TypeError("material must be CredentialMaterial")
        self._material = material

    def __repr__(self) -> str:
        return "CredentialMaterialSensitiveOutputInspector(<redacted>)"

    def inspect(self, *, stdout: bytes, stderr: bytes) -> SensitiveOutputInspection:
        if type(stdout) is not bytes or type(stderr) is not bytes:
            raise TypeError("stdout and stderr must be bytes")
        try:
            detected = self._material.contains_sensitive_value(
                stdout
            ) or self._material.contains_sensitive_value(stderr)
        except BaseException:
            return SensitiveOutputInspection(
                inspection_completed=False,
                secret_exposure_detected=True,
            )
        return SensitiveOutputInspection(
            inspection_completed=True,
            secret_exposure_detected=detected,
        )


class ContainerCredentialStoreSensitiveOutputInspector:
    """Delegate inspection to a container-local scanner command."""

    def __init__(
        self,
        *,
        scanner_command: Callable[[bytes, bytes], bool],
    ) -> None:
        if not callable(scanner_command):
            raise TypeError("scanner_command must be callable")
        self._scanner_command = scanner_command

    def __repr__(self) -> str:
        return "ContainerCredentialStoreSensitiveOutputInspector(<injected-scanner>)"

    def inspect(self, *, stdout: bytes, stderr: bytes) -> SensitiveOutputInspection:
        if type(stdout) is not bytes or type(stderr) is not bytes:
            raise TypeError("stdout and stderr must be bytes")
        try:
            detected = self._scanner_command(stdout, stderr)
            if type(detected) is not bool:
                raise TypeError
        except BaseException:
            return SensitiveOutputInspection(
                inspection_completed=False,
                secret_exposure_detected=True,
            )
        return SensitiveOutputInspection(
            inspection_completed=True,
            secret_exposure_detected=detected,
        )
