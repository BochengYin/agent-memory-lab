from __future__ import annotations

import hashlib
import io
import json
import os
import stat
from pathlib import Path

import pytest

from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from tools.production_runtime_lock import build as runtime_lock_cli
from tools.production_runtime_lock.builder import (
    CoreV1Batch1RuntimeLockInputs,
    ProductionRuntimeLockBuildError,
    ProductionRuntimeLockGate,
)

_SCHEMA_VERSION = "agent-memory-lab.production-runtime-lock-build/v1"
_LOCK_BYTES = b'{"schema_version":"example-runtime-lock/v1"}\n'
_PROJECT_OAUTH_SOURCE = build_project_oauth_source_runtime_configuration(
    helper_executable=Path(
        "/Users/test/.agent-memory-lab/oauth/bin/" "agent-memory-lab-oauth-keychain"
    ),
    helper_content_sha256="9" * 64,
    lock_root=Path("/Users/test/.agent-memory-lab/oauth/locks"),
)


def _inputs(tmp_path: Path) -> CoreV1Batch1RuntimeLockInputs:
    return CoreV1Batch1RuntimeLockInputs(
        claude_declared_gateway_result=tmp_path / "claude.json",
        codex_declared_gateway_result=tmp_path / "codex.json",
        provider_hook_live_result=tmp_path / "hooks.json",
        production_image_admission_result=tmp_path / "images.json",
        production_image_lock=tmp_path / "production-image.lock.json",
        agent_image_admission_manifest=tmp_path / "agent-image-admission.json",
        evaluator_image_admission_manifest=(tmp_path / "evaluator-image-admission.json"),
        project_oauth_source=_PROJECT_OAUTH_SOURCE,
    )


def _use_fixed_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> list[CoreV1Batch1RuntimeLockInputs]:
    received: list[CoreV1Batch1RuntimeLockInputs] = []

    def build(inputs: CoreV1Batch1RuntimeLockInputs) -> bytes:
        received.append(inputs)
        return _LOCK_BYTES

    monkeypatch.setattr(
        runtime_lock_cli,
        "build_core_v1_batch_1_runtime_lock",
        build,
    )
    return received


def _arguments(
    inputs: CoreV1Batch1RuntimeLockInputs,
    output: Path,
) -> list[str]:
    source = inputs.project_oauth_source
    return [
        "--claude-declared-gateway-result",
        str(inputs.claude_declared_gateway_result),
        "--codex-declared-gateway-result",
        str(inputs.codex_declared_gateway_result),
        "--provider-hook-live-result",
        str(inputs.provider_hook_live_result),
        "--production-image-admission-result",
        str(inputs.production_image_admission_result),
        "--production-image-lock",
        str(inputs.production_image_lock),
        "--agent-image-admission-manifest",
        str(inputs.agent_image_admission_manifest),
        "--evaluator-image-admission-manifest",
        str(inputs.evaluator_image_admission_manifest),
        "--project-oauth-helper-executable",
        str(source.helper_executable),
        "--project-oauth-helper-content-sha256",
        source.helper_content_sha256,
        "--project-oauth-lock-root",
        str(source.lock_root),
        "--output",
        str(output),
    ]


def test_cli_maps_all_inputs_and_exclusively_writes_the_exact_runtime_lock(
    tmp_path: Path,
    monkeypatch,
) -> None:
    inputs = _inputs(tmp_path)
    received = _use_fixed_builder(monkeypatch)
    output = tmp_path / "runtime-lock.json"
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = runtime_lock_cli.main(
        _arguments(inputs, output),
        stdout=stdout,
        stderr=stderr,
    )

    expected_envelope = {
        "output": str(output),
        "runtime_lock_sha256": hashlib.sha256(_LOCK_BYTES).hexdigest(),
        "schema_version": _SCHEMA_VERSION,
        "status": "passed",
    }
    assert exit_code == 0
    assert received == [inputs]
    assert output.read_bytes() == _LOCK_BYTES
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert stdout.getvalue() == (
        json.dumps(
            expected_envelope,
            allow_nan=False,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )
    assert stderr.getvalue() == ""


def _run(
    inputs: CoreV1Batch1RuntimeLockInputs,
    output: Path,
) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    exit_code = runtime_lock_cli.main(
        _arguments(inputs, output),
        stdout=stdout,
        stderr=stderr,
    )
    return exit_code, stdout.getvalue(), stderr.getvalue()


def _generic_failure_line() -> str:
    return (
        json.dumps(
            {
                "gate": "runtime_lock_build_failed",
                "schema_version": _SCHEMA_VERSION,
                "status": "failed",
            },
            allow_nan=False,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )


def test_cli_never_replaces_an_existing_output(
    tmp_path: Path,
    monkeypatch,
) -> None:
    inputs = _inputs(tmp_path)
    _use_fixed_builder(monkeypatch)
    output = tmp_path / "runtime-lock.json"
    output.write_bytes(b"existing-owner-content")

    exit_code, stdout, stderr = _run(inputs, output)

    assert exit_code == 1
    assert stdout == _generic_failure_line()
    assert stderr == ""
    assert output.read_bytes() == b"existing-owner-content"


def test_cli_rejects_an_existing_output_symlink_without_touching_its_target(
    tmp_path: Path,
    monkeypatch,
) -> None:
    inputs = _inputs(tmp_path)
    _use_fixed_builder(monkeypatch)
    target = tmp_path / "external.json"
    target.write_bytes(b"external-owner-content")
    output = tmp_path / "runtime-lock.json"
    output.symlink_to(target)

    exit_code, stdout, stderr = _run(inputs, output)

    assert exit_code == 1
    assert stdout == _generic_failure_line()
    assert stderr == ""
    assert output.is_symlink()
    assert target.read_bytes() == b"external-owner-content"


@pytest.mark.parametrize("parent_kind", ("missing", "symlink", "regular_file"))
def test_cli_rejects_an_output_with_an_unsafe_parent(
    tmp_path: Path,
    monkeypatch,
    parent_kind: str,
) -> None:
    inputs = _inputs(tmp_path)
    _use_fixed_builder(monkeypatch)
    parent = tmp_path / "unsafe-parent"
    if parent_kind == "symlink":
        real_parent = tmp_path / "real-parent"
        real_parent.mkdir()
        parent.symlink_to(real_parent, target_is_directory=True)
    elif parent_kind == "regular_file":
        parent.write_bytes(b"not-a-directory")
    output = parent / "runtime-lock.json"

    exit_code, stdout, stderr = _run(inputs, output)

    assert exit_code == 1
    assert stdout == _generic_failure_line()
    assert stderr == ""
    assert not output.exists()


def test_cli_rejects_a_relative_output_path(
    tmp_path: Path,
    monkeypatch,
) -> None:
    inputs = _inputs(tmp_path)
    _use_fixed_builder(monkeypatch)
    output = Path("relative-runtime-lock.json")

    exit_code, stdout, stderr = _run(inputs, output)

    assert exit_code == 1
    assert stdout == _generic_failure_line()
    assert stderr == ""
    assert not output.exists()


def test_cli_retries_short_writes_until_the_complete_lock_is_durable(
    tmp_path: Path,
    monkeypatch,
) -> None:
    inputs = _inputs(tmp_path)
    _use_fixed_builder(monkeypatch)
    output = tmp_path / "runtime-lock.json"
    real_write = os.write

    def short_write(descriptor: int, content: bytes | memoryview) -> int:
        return real_write(descriptor, bytes(content[:7]))

    monkeypatch.setattr(runtime_lock_cli.os, "write", short_write)

    exit_code, _stdout, stderr = _run(inputs, output)

    assert exit_code == 0
    assert stderr == ""
    assert output.read_bytes() == _LOCK_BYTES


def test_cli_removes_its_partial_output_when_a_write_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    inputs = _inputs(tmp_path)
    _use_fixed_builder(monkeypatch)
    output = tmp_path / "runtime-lock.json"

    def fail_write(_descriptor: int, _content: bytes | memoryview) -> int:
        raise OSError("SENSITIVE-WRITE-FAILURE")

    monkeypatch.setattr(runtime_lock_cli.os, "write", fail_write)

    exit_code, stdout, stderr = _run(inputs, output)

    assert exit_code == 1
    assert stdout == _generic_failure_line()
    assert stderr == ""
    assert not output.exists()
    assert "SENSITIVE-WRITE-FAILURE" not in stdout


def test_cli_removes_its_output_when_file_fsync_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    inputs = _inputs(tmp_path)
    _use_fixed_builder(monkeypatch)
    output = tmp_path / "runtime-lock.json"
    real_fsync = os.fsync

    def fail_regular_file_fsync(descriptor: int) -> None:
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("SENSITIVE-FILE-FSYNC-FAILURE")
        real_fsync(descriptor)

    monkeypatch.setattr(runtime_lock_cli.os, "fsync", fail_regular_file_fsync)

    exit_code, stdout, stderr = _run(inputs, output)

    assert exit_code == 1
    assert stdout == _generic_failure_line()
    assert stderr == ""
    assert not output.exists()
    assert "SENSITIVE-FILE-FSYNC-FAILURE" not in stdout


def test_cli_removes_its_output_when_parent_fsync_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    inputs = _inputs(tmp_path)
    _use_fixed_builder(monkeypatch)
    output = tmp_path / "runtime-lock.json"
    real_fsync = os.fsync
    directory_fsync_count = 0

    def fail_first_directory_fsync(descriptor: int) -> None:
        nonlocal directory_fsync_count
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            directory_fsync_count += 1
            if directory_fsync_count == 1:
                raise OSError("SENSITIVE-PARENT-FSYNC-FAILURE")
        real_fsync(descriptor)

    monkeypatch.setattr(
        runtime_lock_cli.os,
        "fsync",
        fail_first_directory_fsync,
    )

    exit_code, stdout, stderr = _run(inputs, output)

    assert exit_code == 1
    assert stdout == _generic_failure_line()
    assert stderr == ""
    assert not output.exists()
    assert "SENSITIVE-PARENT-FSYNC-FAILURE" not in stdout


def test_failed_cleanup_does_not_unlink_a_replacement_inode(
    tmp_path: Path,
    monkeypatch,
) -> None:
    inputs = _inputs(tmp_path)
    _use_fixed_builder(monkeypatch)
    output = tmp_path / "runtime-lock.json"
    real_fsync = os.fsync
    replaced = False

    def replace_before_file_fsync_failure(descriptor: int) -> None:
        nonlocal replaced
        if stat.S_ISREG(os.fstat(descriptor).st_mode) and not replaced:
            output.unlink()
            output.write_bytes(b"replacement-owner-content")
            replaced = True
            raise OSError("SENSITIVE-REPLACEMENT-FAILURE")
        real_fsync(descriptor)

    monkeypatch.setattr(
        runtime_lock_cli.os,
        "fsync",
        replace_before_file_fsync_failure,
    )

    exit_code, stdout, stderr = _run(inputs, output)

    assert exit_code == 1
    assert stdout == _generic_failure_line()
    assert stderr == ""
    assert output.read_bytes() == b"replacement-owner-content"


def test_typed_builder_gate_is_the_only_failure_detail_emitted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _inputs(tmp_path)
    output = tmp_path / "runtime-lock.json"

    def reject(_inputs: CoreV1Batch1RuntimeLockInputs) -> bytes:
        try:
            raise ValueError("SENSITIVE-EVIDENCE")
        except ValueError as sensitive:
            raise ProductionRuntimeLockBuildError(
                ProductionRuntimeLockGate.EVIDENCE_NOT_CANONICAL,
                evidence_ids=("claude-declared-gateways-oauth-refresh",),
            ) from sensitive

    monkeypatch.setattr(
        runtime_lock_cli,
        "build_core_v1_batch_1_runtime_lock",
        reject,
    )

    exit_code, stdout, stderr = _run(inputs, output)

    expected = {
        "evidence_ids": ["claude-declared-gateways-oauth-refresh"],
        "gate": "evidence_not_canonical",
        "schema_version": _SCHEMA_VERSION,
        "status": "failed",
    }
    assert exit_code == 1
    assert stdout == (
        json.dumps(
            expected,
            allow_nan=False,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )
    assert stderr == ""
    assert "SENSITIVE-EVIDENCE" not in stdout
    assert not output.exists()


def test_cli_sanitizes_an_unknown_argument_without_raising_system_exit(
    tmp_path: Path,
) -> None:
    inputs = _inputs(tmp_path)
    output = tmp_path / "runtime-lock.json"
    stdout = io.StringIO()
    stderr = io.StringIO()
    sentinel = "SENSITIVE-UNKNOWN-ARGUMENT"

    exit_code = runtime_lock_cli.main(
        [*_arguments(inputs, output), f"--unexpected={sentinel}"],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 1
    assert stdout.getvalue() == _generic_failure_line()
    assert stderr.getvalue() == ""
    assert sentinel not in stdout.getvalue()
    assert not output.exists()


def test_cli_sanitizes_a_missing_argument_value_without_raising_system_exit(
    tmp_path: Path,
) -> None:
    inputs = _inputs(tmp_path)
    output = tmp_path / "runtime-lock.json"
    stdout = io.StringIO()
    stderr = io.StringIO()
    arguments_without_output_value = _arguments(inputs, output)[:-1]

    exit_code = runtime_lock_cli.main(
        arguments_without_output_value,
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 1
    assert stdout.getvalue() == _generic_failure_line()
    assert stderr.getvalue() == ""
    assert not output.exists()
