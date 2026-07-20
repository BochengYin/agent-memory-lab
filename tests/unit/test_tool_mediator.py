from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.execution import tool_mediator
from agent_memory_lab.execution.tool_mediator import (
    HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
    HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_VERSION,
    HarnessToolMediatorEntrypoint,
    ToolMediatorDenied,
    ToolMediatorPolicy,
    build_authoritative_tool_descriptor,
)
from agent_memory_lab.models.tool_mediator import ToolMediatorDenialPolicy


def _descriptor(executable: Path):
    return build_authoritative_tool_descriptor(
        contribution_id="ai-wiki-tool",
        public_executable="aiwiki-toolkit",
        artifact_evidence_id="ai-wiki-toolkit-image-evidence",
        artifact_version="0.1.0",
        artifact_source_revision="a" * 40,
        artifact_path=PurePosixPath(str(executable)),
        artifact_content_sha256=hashlib.sha256(executable.read_bytes()).hexdigest(),
        allowed_subcommands=(("record-reuse",), ("record-reuse-check",)),
    )


def test_authoritative_descriptor_records_the_complete_fail_closed_contract(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "aiwiki-toolkit"
    executable.write_bytes(b"#!/bin/sh\nexit 0\n")
    executable.chmod(0o555)

    descriptor = _descriptor(executable)

    assert descriptor.mediator_implementation_id == HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID
    assert (
        descriptor.mediator_implementation_version == HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_VERSION
    )
    assert len(descriptor.mediator_configuration_sha256) == 64
    assert descriptor.artifact_path == PurePosixPath(str(executable))
    assert descriptor.allowed_argv_prefixes == (
        ("aiwiki-toolkit", "record-reuse"),
        ("aiwiki-toolkit", "record-reuse-check"),
    )
    assert descriptor.denial_policy is ToolMediatorDenialPolicy.EXACT_ARGV_PREFIX_FAIL_CLOSED


@pytest.mark.parametrize(
    "requested_argv, expected_message",
    [
        ("aiwiki-toolkit record-reuse", "shell strings"),
        (("/opt/agent-memory-lab/bin/aiwiki-toolkit", "record-reuse"), r"argv\[0\]"),
        (("aiwiki-toolkit", "route"), "authoritative argv prefix"),
        (("aiwiki-toolkit", "doctor"), "authoritative argv prefix"),
        (("aiwiki-toolkit", "work-suggestion"), "authoritative argv prefix"),
        (("aiwiki-toolkit", "record-reuse-extra"), "authoritative argv prefix"),
    ],
)
def test_mediator_denies_every_surface_outside_exact_prefixes(
    tmp_path: Path,
    requested_argv: object,
    expected_message: str,
) -> None:
    executable = tmp_path / "aiwiki-toolkit"
    executable.write_bytes(b"#!/bin/sh\nexit 0\n")
    executable.chmod(0o555)
    policy = ToolMediatorPolicy((_descriptor(executable),))

    with pytest.raises(ToolMediatorDenied, match=expected_message):
        policy.authorize(requested_argv)  # type: ignore[arg-type]


def test_mediator_allows_arguments_after_an_exact_authoritative_prefix(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "aiwiki-toolkit"
    executable.write_bytes(b"#!/bin/sh\nexit 0\n")
    executable.chmod(0o555)
    policy = ToolMediatorPolicy((_descriptor(executable),))

    with policy.authorize(("aiwiki-toolkit", "record-reuse", "--task-id", "task-1")) as authorized:
        assert authorized.public_argv == (
            "aiwiki-toolkit",
            "record-reuse",
            "--task-id",
            "task-1",
        )
        assert authorized.executable_argv[1:] == authorized.public_argv[1:]
        os.lseek(authorized.executable_file_descriptor, 0, os.SEEK_SET)
        assert (
            hashlib.sha256(os.read(authorized.executable_file_descriptor, 1024 * 1024)).hexdigest()
            == hashlib.sha256(executable.read_bytes()).hexdigest()
        )


def test_mediator_rejects_artifact_symlinks(tmp_path: Path) -> None:
    real_executable = tmp_path / "real-aiwiki-toolkit"
    real_executable.write_bytes(b"#!/bin/sh\nexit 0\n")
    real_executable.chmod(0o555)
    symlink = tmp_path / "aiwiki-toolkit"
    symlink.symlink_to(real_executable)
    descriptor = build_authoritative_tool_descriptor(
        contribution_id="ai-wiki-tool",
        public_executable="aiwiki-toolkit",
        artifact_evidence_id="ai-wiki-toolkit-image-evidence",
        artifact_version="0.1.0",
        artifact_source_revision="a" * 40,
        artifact_path=PurePosixPath(str(symlink)),
        artifact_content_sha256=hashlib.sha256(real_executable.read_bytes()).hexdigest(),
        allowed_subcommands=(("record-reuse",),),
    )

    with pytest.raises(ToolMediatorDenied, match="symbolic link"):
        ToolMediatorPolicy((descriptor,)).authorize(("aiwiki-toolkit", "record-reuse"))


def test_mediator_rejects_content_identity_drift(tmp_path: Path) -> None:
    executable = tmp_path / "aiwiki-toolkit"
    executable.write_bytes(b"#!/bin/sh\nexit 0\n")
    executable.chmod(0o555)
    descriptor = _descriptor(executable)
    executable.chmod(0o755)
    executable.write_bytes(b"#!/bin/sh\nexit 9\n")
    executable.chmod(0o555)

    with pytest.raises(ToolMediatorDenied, match="content identity"):
        ToolMediatorPolicy((descriptor,)).authorize(("aiwiki-toolkit", "record-reuse"))


def test_harness_entrypoint_executes_only_the_verified_fd_without_a_shell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = tmp_path / "aiwiki-toolkit"
    executable.write_bytes(b"#!/bin/sh\nexit 0\n")
    executable.chmod(0o555)
    observed: dict[str, object] = {}

    def recording_run(argv, **kwargs):
        observed["argv"] = tuple(argv)
        observed.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, b"ok", b"")

    monkeypatch.setattr(tool_mediator.subprocess, "run", recording_run)

    completed = HarnessToolMediatorEntrypoint(
        ToolMediatorPolicy((_descriptor(executable),))
    ).invoke(("aiwiki-toolkit", "record-reuse", "--task-id", "task-1"))

    assert completed.returncode == 0
    assert observed["shell"] is False
    assert observed["close_fds"] is True
    assert observed["argv"][1:] == ("record-reuse", "--task-id", "task-1")
    assert observed["pass_fds"] == (int(str(observed["argv"][0]).rsplit("/", 1)[1]),)


def test_policy_rejects_overlapping_prefixes_across_descriptors(tmp_path: Path) -> None:
    executable = tmp_path / "aiwiki-toolkit"
    executable.write_bytes(b"#!/bin/sh\nexit 0\n")
    executable.chmod(0o555)
    artifact_hash = hashlib.sha256(executable.read_bytes()).hexdigest()
    shorter = build_authoritative_tool_descriptor(
        contribution_id="shorter",
        public_executable="aiwiki-toolkit",
        artifact_evidence_id="ai-wiki-toolkit-image-evidence",
        artifact_version="0.1.0",
        artifact_source_revision="a" * 40,
        artifact_path=PurePosixPath(str(executable)),
        artifact_content_sha256=artifact_hash,
        allowed_subcommands=(("record",),),
    )
    longer = build_authoritative_tool_descriptor(
        contribution_id="longer",
        public_executable="aiwiki-toolkit",
        artifact_evidence_id="ai-wiki-toolkit-image-evidence",
        artifact_version="0.1.0",
        artifact_source_revision="a" * 40,
        artifact_path=PurePosixPath(str(executable)),
        artifact_content_sha256=artifact_hash,
        allowed_subcommands=(("record", "check"),),
    )

    with pytest.raises(ValueError, match="must not overlap"):
        ToolMediatorPolicy((shorter, longer))
