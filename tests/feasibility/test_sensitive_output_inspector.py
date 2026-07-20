from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.feasibility_checks._support.credential_sandbox import (
    open_credential_material,
)
from tools.feasibility_checks._support.sensitive_output_inspector import (
    ContainerCredentialStoreSensitiveOutputInspector,
    CredentialMaterialSensitiveOutputInspector,
    SensitiveOutputInspection,
)


def test_file_credential_inspector_reports_exposure_without_returning_secret(
    tmp_path: Path,
) -> None:
    secret = "synthetic-inspector-secret-1234567890"
    source = tmp_path / "auth.json"
    source.write_text(json.dumps({"access_token": secret}), encoding="utf-8")
    source.chmod(0o600)

    with open_credential_material(source) as material:
        inspector = CredentialMaterialSensitiveOutputInspector(material)
        inspection = inspector.inspect(
            stdout=f"Bearer {secret}".encode(),
            stderr=b"",
        )

    assert inspection == SensitiveOutputInspection(
        inspection_completed=True,
        secret_exposure_detected=True,
    )
    assert secret not in repr(inspector)
    assert secret not in repr(inspection)


def test_file_credential_inspector_fails_closed_when_material_is_unavailable(
    tmp_path: Path,
) -> None:
    secret = "synthetic-closed-material-secret-1234567890"
    source = tmp_path / "auth.json"
    source.write_text(json.dumps({"access_token": secret}), encoding="utf-8")
    source.chmod(0o600)

    with open_credential_material(source) as material:
        inspector = CredentialMaterialSensitiveOutputInspector(material)

    inspection = inspector.inspect(stdout=b"apparently safe", stderr=b"")

    assert inspection == SensitiveOutputInspection(
        inspection_completed=False,
        secret_exposure_detected=True,
    )
    assert secret not in repr(inspection)


def test_container_store_inspector_reports_only_the_injected_scanner_verdict() -> None:
    secret = b"synthetic-container-store-secret-1234567890"

    def scan_captured_output(stdout: bytes, stderr: bytes) -> bool:
        return secret in stdout or secret in stderr

    inspector = ContainerCredentialStoreSensitiveOutputInspector(
        scanner_command=scan_captured_output,
    )

    inspection = inspector.inspect(stdout=b"safe stdout", stderr=b"prefix:" + secret)

    assert inspection == SensitiveOutputInspection(
        inspection_completed=True,
        secret_exposure_detected=True,
    )
    assert secret.decode() not in repr(inspector)
    assert secret.decode() not in repr(inspection)


def test_container_store_inspector_returns_a_completed_safe_verdict() -> None:
    inspector = ContainerCredentialStoreSensitiveOutputInspector(
        scanner_command=lambda stdout, stderr: False,
    )

    inspection = inspector.inspect(stdout=b"safe stdout", stderr=b"safe stderr")

    assert inspection == SensitiveOutputInspection(
        inspection_completed=True,
        secret_exposure_detected=False,
    )


def test_container_store_inspector_fails_closed_without_returning_scanner_error() -> None:
    secret = "synthetic-scanner-error-secret-1234567890"

    def fail_scanner(stdout: bytes, stderr: bytes) -> bool:
        del stdout, stderr
        raise RuntimeError(secret)

    inspector = ContainerCredentialStoreSensitiveOutputInspector(
        scanner_command=fail_scanner,
    )

    inspection = inspector.inspect(stdout=b"apparently safe", stderr=b"")

    assert inspection == SensitiveOutputInspection(
        inspection_completed=False,
        secret_exposure_detected=True,
    )
    assert secret not in repr(inspector)
    assert secret not in repr(inspection)


def test_incomplete_inspection_cannot_be_constructed_as_safe() -> None:
    with pytest.raises(ValueError, match="must fail closed"):
        SensitiveOutputInspection(
            inspection_completed=False,
            secret_exposure_detected=False,
        )
