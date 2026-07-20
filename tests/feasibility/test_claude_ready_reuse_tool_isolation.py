from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.check import (  # noqa: E501
    CLAUDE_RAW_TOOL_MASK_MOUNT_OPTIONS,
    build_claude_agent_container_create_arguments,
)

IMAGE_CONTENT_ID = "sha256:" + "a" * 64


def test_v5_agent_create_masks_raw_tools_with_root_only_tmpfs_exactly_once() -> None:
    arguments = build_claude_agent_container_create_arguments(
        container_name="claude-agent-one",
        image_content_id=IMAGE_CONTENT_ID,
        network_name="claude-agent-internal",
        dns_forwarder_ipv4="172.28.0.53",
        raw_tool_mask_mount_options=CLAUDE_RAW_TOOL_MASK_MOUNT_OPTIONS,
    )

    mounts = tuple(
        arguments[index + 1] for index, value in enumerate(arguments[:-1]) if value == "--mount"
    )

    assert mounts == (
        "type=tmpfs,destination=/opt/agent-memory-lab/raw-tools,tmpfs-mode=0700,tmpfs-size=64k",
    )
    assert not any(value.startswith("/opt/agent-memory-lab/raw-tools:") for value in arguments)


def test_v5_agent_create_rejects_the_non_preserved_mode_000_contract() -> None:
    with pytest.raises(ValueError, match="raw_tool_mask_mount_options"):
        build_claude_agent_container_create_arguments(
            container_name="claude-agent-one",
            image_content_id=IMAGE_CONTENT_ID,
            network_name="claude-agent-internal",
            dns_forwarder_ipv4="172.28.0.53",
            raw_tool_mask_mount_options=(
                "type=tmpfs,destination=/opt/agent-memory-lab/raw-tools,"
                "tmpfs-mode=000,tmpfs-size=64k"
            ),
        )


def test_v5_tool_isolation_proves_root_only_mask_and_public_client_denial(
    tmp_path: Path,
) -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude_ready_reuse import (  # noqa: E501
        ClaudeProductionToolIsolationEvidence,
    )
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_tool_isolation import (  # noqa: E501
        prove_claude_ready_reuse_tool_isolation,
    )

    calls: list[list[str]] = []

    def runner(arguments, **_kwargs):
        calls.append(arguments)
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

    evidence = prove_claude_ready_reuse_tool_isolation(
        IsolatedDockerClient(tmp_path, runner=runner),
        container_name="claude-agent-one",
        raw_tool_mask_mount_exact=True,
    )

    assert evidence == ClaudeProductionToolIsolationEvidence(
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
    assert calls[0][1:5] == [
        "exec",
        "--user",
        "10001:10001",
        "claude-agent-one",
    ]
    assert calls[1][1:] == [
        "exec",
        "--user",
        "10001:10001",
        "claude-agent-one",
        "/usr/local/bin/aiwiki-toolkit",
        "record-reuse",
    ]


def test_v5_tool_isolation_fails_closed_when_mode_is_not_0700(
    tmp_path: Path,
) -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_tool_isolation import (  # noqa: E501
        prove_claude_ready_reuse_tool_isolation,
    )

    calls: list[list[str]] = []

    def runner(arguments, **_kwargs):
        calls.append(arguments)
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
                        "raw_tool_root_mode_0700": False,
                        "raw_tool_root_mount_present": True,
                        "raw_tool_root_owned_by_root": True,
                    }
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

    evidence = prove_claude_ready_reuse_tool_isolation(
        IsolatedDockerClient(tmp_path, runner=runner),
        container_name="claude-agent-one",
        raw_tool_mask_mount_exact=True,
    )

    assert evidence.all_proven is False
    assert evidence.public_client_denied_without_mediator is False
    assert len(calls) == 1
