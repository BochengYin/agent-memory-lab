from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

import pytest

from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)


def _exact_raw_tool_mask_inspection() -> dict[str, object]:
    return {
        "HostConfig": {
            "Mounts": [
                {
                    "Type": "tmpfs",
                    "Target": "/opt/agent-memory-lab/raw-tools",
                    "TmpfsOptions": {
                        "SizeBytes": 64 * 1024,
                        "Mode": 0o700,
                    },
                }
            ]
        },
        "Mounts": [
            {
                "Type": "tmpfs",
                "Destination": "/opt/agent-memory-lab/raw-tools",
                "Source": "",
                "RW": True,
            }
        ],
    }


def test_v3_agent_create_masks_raw_tools_with_root_only_tmpfs_exactly_once() -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check import (  # noqa: E501
        CODEX_READY_REUSE_RAW_TOOL_MASK_MOUNT_OPTIONS,
        _agent_container_create_arguments,
    )

    arguments = _agent_container_create_arguments(
        container_name="codex-agent-one",
        image_content_id="sha256:" + "a" * 64,
        internal_network_name="codex-internal",
        model_gateway_name="model-gateway",
        auth_gateway_name="oauth-gateway",
        dns_forwarder_ipv4="172.28.0.53",
        raw_tool_mask_mount_options=(CODEX_READY_REUSE_RAW_TOOL_MASK_MOUNT_OPTIONS),
    )

    mounts = tuple(
        arguments[index + 1] for index, value in enumerate(arguments[:-1]) if value == "--mount"
    )

    assert mounts == (
        "type=tmpfs,destination=/opt/agent-memory-lab/raw-tools,tmpfs-mode=0700,tmpfs-size=64k",
    )
    assert not any(value.startswith("/opt/agent-memory-lab/raw-tools:") for value in arguments)


def test_v3_agent_create_rejects_the_non_preserved_mode_000_contract() -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check import (  # noqa: E501
        _agent_container_create_arguments,
    )

    with pytest.raises(ValueError, match="raw_tool_mask_mount_options"):
        _agent_container_create_arguments(
            container_name="codex-agent-one",
            image_content_id="sha256:" + "a" * 64,
            internal_network_name="codex-internal",
            model_gateway_name="model-gateway",
            auth_gateway_name="oauth-gateway",
            dns_forwarder_ipv4="172.28.0.53",
            raw_tool_mask_mount_options=(
                "type=tmpfs,destination=/opt/agent-memory-lab/raw-tools,"
                "tmpfs-mode=000,tmpfs-size=64k"
            ),
        )


def test_codex_ready_reuse_proves_mask_and_public_client_denial(
    tmp_path: Path,
) -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_tool_isolation import (  # noqa: E501
        CodexReadyReuseToolIsolationEvidence,
        prove_codex_ready_reuse_tool_isolation,
    )

    calls: list[list[str]] = []

    def runner(arguments, **_kwargs):
        calls.append(arguments)
        if "{{json .}}" in arguments:
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(_exact_raw_tool_mask_inspection()) + "\n",
                "",
            )
        if "/usr/bin/python3" in arguments:
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(
                    {
                        "agent_identity_exact": True,
                        "mediator_socket_absent": True,
                        "public_client_executable": True,
                        "raw_tool_read_denied": True,
                        "raw_tool_root_list_denied": True,
                        "raw_tool_root_mode_0700": True,
                        "raw_tool_root_mount_present": True,
                        "raw_tool_root_owned_by_root": True,
                    },
                    separators=(",", ":"),
                    sort_keys=True,
                )
                + "\n",
                "",
            )
        return subprocess.CompletedProcess(
            arguments,
            125,
            "",
            "aiwiki-toolkit: harness mediator unavailable\n",
        )

    evidence = prove_codex_ready_reuse_tool_isolation(
        IsolatedDockerClient(tmp_path, runner=runner),
        container_name="codex-agent-one",
    )

    assert evidence == CodexReadyReuseToolIsolationEvidence(
        raw_tool_mask_mount_exact=True,
        agent_identity_exact=True,
        raw_tool_root_mount_present=True,
        raw_tool_root_owned_by_root=True,
        raw_tool_root_mode_0700=True,
        raw_tool_root_list_denied=True,
        raw_tool_read_denied=True,
        public_client_executable=True,
        mediator_socket_absent=True,
        public_client_denied_without_mediator=True,
    )
    assert evidence.raw_tools_masked is True
    assert evidence.public_client_without_mediator_denied is True
    assert calls[0][1:] == [
        "container",
        "inspect",
        "codex-agent-one",
        "--format",
        "{{json .}}",
    ]
    assert calls[1][1:5] == [
        "exec",
        "--user",
        "10001:10001",
        "codex-agent-one",
    ]
    assert calls[2][1:] == [
        "exec",
        "--user",
        "10001:10001",
        "codex-agent-one",
        "/usr/local/bin/aiwiki-toolkit",
        "record-reuse",
    ]


@pytest.mark.parametrize(
    "failed_field",
    (
        "raw_tool_mask_mode_exact",
        "raw_tool_mask_size_exact",
        "raw_tool_mask_runtime_present",
        "agent_identity_exact",
        "mediator_socket_absent",
        "public_client_executable",
        "raw_tool_read_denied",
        "raw_tool_root_list_denied",
        "raw_tool_root_mode_0700",
        "raw_tool_root_mount_present",
        "raw_tool_root_owned_by_root",
    ),
)
def test_codex_ready_reuse_tool_isolation_does_not_invoke_public_client_when_a_precondition_fails(
    tmp_path: Path,
    failed_field: str,
) -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_tool_isolation import (  # noqa: E501
        prove_codex_ready_reuse_tool_isolation,
    )

    calls: list[list[str]] = []

    def runner(arguments, **_kwargs):
        calls.append(arguments)
        if "{{json .}}" in arguments:
            inspection = _exact_raw_tool_mask_inspection()
            if failed_field == "raw_tool_mask_mode_exact":
                inspection["HostConfig"]["Mounts"][0]["TmpfsOptions"]["Mode"] = 0
            elif failed_field == "raw_tool_mask_size_exact":
                inspection["HostConfig"]["Mounts"][0]["TmpfsOptions"]["SizeBytes"] = 128 * 1024
            elif failed_field == "raw_tool_mask_runtime_present":
                inspection["Mounts"] = []
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(inspection) + "\n",
                "",
            )
        if "/usr/bin/python3" in arguments:
            payload = {
                "agent_identity_exact": True,
                "mediator_socket_absent": True,
                "public_client_executable": True,
                "raw_tool_read_denied": True,
                "raw_tool_root_list_denied": True,
                "raw_tool_root_mode_0700": True,
                "raw_tool_root_mount_present": True,
                "raw_tool_root_owned_by_root": True,
            }
            if not failed_field.startswith("raw_tool_mask_"):
                payload[failed_field] = False
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(payload) + "\n",
                "",
            )
        raise AssertionError("public mediator client must not be invoked")

    evidence = prove_codex_ready_reuse_tool_isolation(
        IsolatedDockerClient(tmp_path, runner=runner),
        container_name="codex-agent-one",
    )

    assert evidence.all_proven is False
    assert evidence.public_client_denied_without_mediator is False
    assert len(calls) == 2


def test_real_docker_codex_v3_agent_proves_the_root_only_raw_tool_mask(
    tmp_path: Path,
) -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (  # noqa: E501
        CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
    )
    from tools.feasibility_checks._support.isolated_docker_client import (
        ExpectedContainerIdentity,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check import (  # noqa: E501
        CODEX_READY_REUSE_RAW_TOOL_MASK_MOUNT_OPTIONS,
        OWNERSHIP_LABEL_KEY,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_tool_isolation import (  # noqa: E501
        prove_codex_ready_reuse_tool_isolation,
    )

    docker = IsolatedDockerClient(tmp_path / "real-docker")
    try:
        image = docker.resolve_local_image(CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        pytest.skip("requires a running Docker daemon")
    if image is None or image.content_id != CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID:
        pytest.skip("requires the exact local production Agent image")

    container_name = f"aml-codex-v3-raw-mask-{uuid.uuid4().hex}"
    container_id: str | None = None
    expected = ExpectedContainerIdentity(
        name=container_name,
        image_content_id=CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
        ownership_label_key=OWNERSHIP_LABEL_KEY,
        ownership_label_value=container_name,
    )
    try:
        container_id = docker.create_container(
            "create",
            "--name",
            container_name,
            "--label",
            f"{OWNERSHIP_LABEL_KEY}={container_name}",
            "--pull",
            "never",
            "--read-only",
            "--mount",
            CODEX_READY_REUSE_RAW_TOOL_MASK_MOUNT_OPTIONS,
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "32",
            "--log-driver",
            "none",
            "--user",
            "10001:10001",
            CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
            "sleep",
            "60",
        )
        docker.run("start", container_id)

        evidence = prove_codex_ready_reuse_tool_isolation(
            docker,
            container_name=container_name,
        )
    finally:
        assert docker.force_remove_container(
            container_id,
            fallback_identity=expected,
        )

    assert evidence.all_proven is True
