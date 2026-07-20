from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (
    cleanup_driver,
    live_check,
    live_contract_check,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_environment import (  # noqa: E501
    ClaudeCleanupContainerTarget,
    ClaudeCleanupManifest,
    ClaudeCleanupNetworkTarget,
    ClaudeCredentialFreeLiveEnvironmentEvidence,
    ClaudeDirectRouteDenialEvidence,
)

IMAGE_ID = "sha256:" + ("a" * 64)


def test_live_entrypoint_refuses_before_docker_oauth_or_model_without_exact_ack(
    capsys,
) -> None:
    assert live_check.main([]) == 2

    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == ("agent-memory-lab.claude-oauth-refresh-live/v4")
    assert payload == {
        "schema_version": live_check.LIVE_SCHEMA_VERSION,
        "check": "container_execution_claude_declared_gateways_refresh",
        "status": "blocked",
        "gate": "exact_live_acknowledgement_required",
    }


def test_historical_v4_live_entrypoint_retires_before_ui_docker_oauth_or_model(
    monkeypatch,
    capsys,
) -> None:
    def forbidden(*_args, **_kwargs):
        pytest.fail("retired v4 entrypoint crossed its historical gate")

    monkeypatch.setattr(subprocess, "run", forbidden)

    assert live_check.main([live_check.LIVE_ACKNOWLEDGEMENT]) == 2
    assert json.loads(capsys.readouterr().out) == {
        "schema_version": "agent-memory-lab.claude-oauth-refresh-live/v4",
        "check": "container_execution_claude_declared_gateways_refresh",
        "status": "blocked",
        "gate": live_check.HISTORICAL_RETIREMENT_GATE,
    }


def test_credential_free_live_entrypoint_rejects_arguments_before_docker(capsys) -> None:
    assert live_contract_check.main(["--unexpected"]) == 2

    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "blocked"
    assert payload["gate"] == "unsupported_arguments"


def test_credential_free_live_entrypoint_reports_denials_without_oauth_or_model(
    monkeypatch,
    capsys,
) -> None:
    class _Docker:
        def run(self, *_arguments, **_kwargs):
            return subprocess.CompletedProcess([], 0, "27.0.0\n", "")

        def resolve_local_image(self, _image):
            return SimpleNamespace(
                content_id=live_contract_check.PINNED_IMAGE_CONTENT_ID,
                platform=live_contract_check.PINNED_IMAGE_PLATFORM,
            )

    monkeypatch.setattr(live_contract_check.shutil, "which", lambda _name: "/usr/bin/docker")
    monkeypatch.setattr(
        live_contract_check, "IsolatedDockerClient", lambda *_args, **_kwargs: _Docker()
    )
    monkeypatch.setattr(
        live_contract_check,
        "run_credential_free_claude_live_environment_probe",
        lambda *_args, **_kwargs: ClaudeCredentialFreeLiveEnvironmentEvidence(
            direct_route_denial=ClaudeDirectRouteDenialEvidence(True, True, True),
            attempt_grants_sealed_without_provider_requests=(True, True),
            declared_gateway_denials_proven_for_attempts=(True, True),
            revoking_new_request_denials_proven_for_attempts=(True, True),
            agent_process_quiescence_proven_for_attempts=(True, True),
            agent_container_removed=True,
            gateway_removed=True,
            dns_forwarder_removed=True,
            networks_removed=True,
        ),
    )

    assert live_contract_check.main([]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["declared_gateway_denials_proven_for_attempts"] == [True, True]
    assert payload["attempt_grants_sealed_without_provider_requests"] == [True, True]
    assert payload["revoking_new_request_denials_proven_for_attempts"] == [True, True]
    assert payload["agent_process_quiescence_proven_for_attempts"] == [True, True]
    assert payload["oauth_started"] is False
    assert payload["model_started"] is False


def test_cleanup_driver_scans_manifest_then_maps_one_gateway_to_two_logical_surfaces(
    monkeypatch,
) -> None:
    events: list[str] = []

    class _Scanner:
        def __init__(self, **_kwargs) -> None:
            events.append("scanner:construct")

        def initialize(self) -> bool:
            events.append("scanner:initialize")
            return True

        def __call__(self, stdout: bytes, stderr: bytes) -> bool:
            assert stdout == _manifest().to_bytes()
            assert stderr == b""
            events.append("scanner:inspect")
            return False

    def destroy(_docker, manifest):
        assert manifest == _manifest()
        events.append("resources:destroy")
        return {
            "agent": True,
            "gateway": True,
            "dns_forwarder": True,
            "internal": True,
            "egress": True,
        }

    monkeypatch.setattr(cleanup_driver, "ClaudeContainerCredentialOutputScanner", _Scanner)
    monkeypatch.setattr(cleanup_driver, "destroy_claude_cleanup_manifest_resources", destroy)

    evidence = cleanup_driver.run_claude_cleanup_driver(
        manifest=_manifest(),
        docker_executable="/usr/bin/docker",
    )

    assert events == [
        "scanner:construct",
        "scanner:initialize",
        "scanner:inspect",
        "resources:destroy",
    ]
    assert evidence["model_gateway_removed"] is True
    assert evidence["oauth_gateway_removed"] is True
    assert evidence["cleanup_control_output_inspected"] is True
    assert evidence["cleanup_control_output_secret_free"] is True
    assert evidence["captured_output_destroyed"] is True


def test_cleanup_driver_never_claims_usage_source_removed_when_gateway_remains(
    monkeypatch,
) -> None:
    class _Scanner:
        def __init__(self, **_kwargs) -> None:
            pass

        def initialize(self) -> bool:
            return True

        def __call__(self, _stdout: bytes, _stderr: bytes) -> bool:
            return False

    monkeypatch.setattr(cleanup_driver, "ClaudeContainerCredentialOutputScanner", _Scanner)
    monkeypatch.setattr(
        cleanup_driver,
        "destroy_claude_cleanup_manifest_resources",
        lambda _docker, _manifest: {
            "agent": True,
            "gateway": False,
            "dns_forwarder": True,
            "internal": True,
            "egress": True,
        },
    )

    evidence = cleanup_driver.run_claude_cleanup_driver(
        manifest=_manifest(),
        docker_executable="/usr/bin/docker",
    )

    assert evidence["model_gateway_removed"] is False
    assert evidence["oauth_gateway_removed"] is False
    assert evidence["usage_source_removed"] is False


def test_cleanup_driver_keeps_physical_removal_evidence_when_observer_is_missing(
    monkeypatch,
) -> None:
    class _MissingScanner:
        def __init__(self, **_kwargs) -> None:
            pass

        def initialize(self) -> bool:
            return False

        def __call__(self, _stdout: bytes, _stderr: bytes) -> bool:
            raise AssertionError("an unavailable cleanup observer must not inspect output")

    monkeypatch.setattr(
        cleanup_driver,
        "ClaudeContainerCredentialOutputScanner",
        _MissingScanner,
    )
    monkeypatch.setattr(
        cleanup_driver,
        "destroy_claude_cleanup_manifest_resources",
        lambda _docker, _manifest: {
            "agent": True,
            "gateway": True,
            "dns_forwarder": True,
            "internal": True,
            "egress": True,
        },
    )

    evidence = cleanup_driver.run_claude_cleanup_driver(
        manifest=_manifest(),
        docker_executable="/usr/bin/docker",
    )

    assert evidence == {
        "agent_container_removed": True,
        "credential_store_destroyed": True,
        "model_gateway_removed": True,
        "oauth_gateway_removed": True,
        "usage_source_removed": True,
        "dns_forwarder_removed": True,
        "networks_removed": True,
        "captured_output_destroyed": True,
        "cleanup_control_output_inspected": False,
        "cleanup_control_output_secret_free": False,
    }


def _manifest() -> ClaudeCleanupManifest:
    return ClaudeCleanupManifest(
        image_content_id=IMAGE_ID,
        containers=(
            ClaudeCleanupContainerTarget("gateway", "aml-gateway", "1" * 64),
            ClaudeCleanupContainerTarget("dns_forwarder", "aml-dns", "2" * 64),
            ClaudeCleanupContainerTarget("agent", "aml-agent", "3" * 64),
        ),
        networks=(
            ClaudeCleanupNetworkTarget("internal", "aml-internal", "4" * 64, True),
            ClaudeCleanupNetworkTarget("egress", "aml-egress", "5" * 64, False),
        ),
        captured_output_destroyed=True,
    )
