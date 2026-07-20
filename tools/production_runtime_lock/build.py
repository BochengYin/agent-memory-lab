"""Build and durably create one exact core-v1 batch-1 runtime lock."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Never, TextIO

from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from tools.production_runtime_lock.builder import (
    CoreV1Batch1RuntimeLockInputs,
    ProductionRuntimeLockBuildError,
    build_core_v1_batch_1_runtime_lock,
)

RESULT_SCHEMA_VERSION = "agent-memory-lab.production-runtime-lock-build/v1"
_GENERIC_FAILURE_GATE = "runtime_lock_build_failed"
_OUTPUT_MODE = 0o600


class _ArgumentParsingFailed(Exception):
    """A malformed command line with no retained parser diagnostic."""


class _SanitizedArgumentParser(argparse.ArgumentParser):
    def error(self, _message: str) -> Never:
        raise _ArgumentParsingFailed from None


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Build from exact local evidence and create the requested output once."""

    output_stream = sys.stdout if stdout is None else stdout
    try:
        arguments = _parser().parse_args(argv)
    except _ArgumentParsingFailed:
        return _emit_generic_failure(output_stream)
    try:
        project_oauth_source = build_project_oauth_source_runtime_configuration(
            helper_executable=arguments.project_oauth_helper_executable,
            helper_content_sha256=(arguments.project_oauth_helper_content_sha256),
            lock_root=arguments.project_oauth_lock_root,
        )
        serialized = build_core_v1_batch_1_runtime_lock(
            CoreV1Batch1RuntimeLockInputs(
                claude_declared_gateway_result=(arguments.claude_declared_gateway_result),
                codex_declared_gateway_result=(arguments.codex_declared_gateway_result),
                provider_hook_live_result=arguments.provider_hook_live_result,
                production_image_admission_result=(arguments.production_image_admission_result),
                production_image_lock=arguments.production_image_lock,
                agent_image_admission_manifest=(arguments.agent_image_admission_manifest),
                evaluator_image_admission_manifest=(arguments.evaluator_image_admission_manifest),
                project_oauth_source=project_oauth_source,
            )
        )
        output = _strict_absolute_output(arguments.output)
        _write_exclusive_durable_file(output, serialized)
    except ProductionRuntimeLockBuildError as error:
        return _emit(
            output_stream,
            {
                "evidence_ids": list(error.evidence_ids),
                "gate": error.gate.value,
                "schema_version": RESULT_SCHEMA_VERSION,
                "status": "failed",
            },
            exit_code=1,
        )
    except BaseException:
        return _emit_generic_failure(output_stream)
    return _emit(
        output_stream,
        {
            "output": str(output),
            "runtime_lock_sha256": hashlib.sha256(serialized).hexdigest(),
            "schema_version": RESULT_SCHEMA_VERSION,
            "status": "passed",
        },
        exit_code=0,
    )


def _parser() -> argparse.ArgumentParser:
    parser = _SanitizedArgumentParser(
        prog="production-runtime-lock-build",
        description=(
            "Build one deterministic core-v1 batch-1 production runtime lock "
            "from existing sanitized evidence."
        ),
        allow_abbrev=False,
    )
    parser.add_argument(
        "--claude-declared-gateway-result",
        type=Path,
        required=True,
    )
    parser.add_argument(
        "--codex-declared-gateway-result",
        type=Path,
        required=True,
    )
    parser.add_argument(
        "--provider-hook-live-result",
        type=Path,
        required=True,
    )
    parser.add_argument(
        "--production-image-admission-result",
        type=Path,
        required=True,
    )
    parser.add_argument("--production-image-lock", type=Path, required=True)
    parser.add_argument(
        "--agent-image-admission-manifest",
        type=Path,
        required=True,
    )
    parser.add_argument(
        "--evaluator-image-admission-manifest",
        type=Path,
        required=True,
    )
    parser.add_argument(
        "--project-oauth-helper-executable",
        type=Path,
        required=True,
    )
    parser.add_argument(
        "--project-oauth-helper-content-sha256",
        required=True,
    )
    parser.add_argument(
        "--project-oauth-lock-root",
        type=Path,
        required=True,
    )
    parser.add_argument("--output", type=Path, required=True)
    return parser


def _emit_generic_failure(stream: TextIO) -> int:
    return _emit(
        stream,
        {
            "gate": _GENERIC_FAILURE_GATE,
            "schema_version": RESULT_SCHEMA_VERSION,
            "status": "failed",
        },
        exit_code=1,
    )


def _strict_absolute_output(output: Path) -> Path:
    if (
        not isinstance(output, Path)
        or not output.is_absolute()
        or ".." in output.parts
        or not output.name
        or "\x00" in str(output)
    ):
        raise ValueError
    return output


def _write_exclusive_durable_file(path: Path, content: bytes) -> None:
    if not isinstance(path, Path) or type(content) is not bytes or not content:
        raise TypeError
    parent = path.parent
    parent_metadata = _safe_parent_metadata(parent)
    parent_descriptor = os.open(
        parent,
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0),
    )
    created_identity: tuple[int, int] | None = None
    file_descriptor: int | None = None
    try:
        _require_same_safe_parent(parent_descriptor, parent_metadata)
        file_descriptor = os.open(
            path.name,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
            _OUTPUT_MODE,
            dir_fd=parent_descriptor,
        )
        created_metadata = os.fstat(file_descriptor)
        _require_created_file(created_metadata)
        created_identity = (
            created_metadata.st_dev,
            created_metadata.st_ino,
        )
        _write_all(file_descriptor, content)
        os.fsync(file_descriptor)
        descriptor_to_close = file_descriptor
        file_descriptor = None
        os.close(descriptor_to_close)
        _require_complete_created_file(
            parent_descriptor=parent_descriptor,
            name=path.name,
            identity=created_identity,
            expected_size=len(content),
        )
        os.fsync(parent_descriptor)
        descriptor_to_close = parent_descriptor
        parent_descriptor = -1
        os.close(descriptor_to_close)
    except BaseException:
        if file_descriptor is not None:
            with suppress(OSError):
                os.close(file_descriptor)
        _remove_only_created_identity(
            parent=parent,
            parent_descriptor=(parent_descriptor if parent_descriptor >= 0 else None),
            name=path.name,
            identity=created_identity,
        )
        raise
    finally:
        if parent_descriptor >= 0:
            with suppress(OSError):
                os.close(parent_descriptor)


def _safe_parent_metadata(parent: Path) -> os.stat_result:
    metadata = os.lstat(parent)
    _require_safe_parent(metadata)
    return metadata


def _require_same_safe_parent(
    descriptor: int,
    expected: os.stat_result,
) -> None:
    actual = os.fstat(descriptor)
    _require_safe_parent(actual)
    if actual.st_dev != expected.st_dev or actual.st_ino != expected.st_ino:
        raise RuntimeError


def _require_safe_parent(metadata: os.stat_result) -> None:
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or stat.S_IMODE(metadata.st_mode) & 0o022
    ):
        raise RuntimeError


def _require_created_file(metadata: os.stat_result) -> None:
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or metadata.st_nlink != 1
        or stat.S_IMODE(metadata.st_mode) != _OUTPUT_MODE
        or metadata.st_size != 0
    ):
        raise RuntimeError


def _write_all(descriptor: int, content: bytes) -> None:
    remaining = memoryview(content)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0 or written > len(remaining):
            raise OSError
        remaining = remaining[written:]


def _require_complete_created_file(
    *,
    parent_descriptor: int,
    name: str,
    identity: tuple[int, int],
    expected_size: int,
) -> None:
    metadata = os.stat(
        name,
        dir_fd=parent_descriptor,
        follow_symlinks=False,
    )
    if (
        (metadata.st_dev, metadata.st_ino) != identity
        or not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != os.geteuid()
        or metadata.st_nlink != 1
        or stat.S_IMODE(metadata.st_mode) != _OUTPUT_MODE
        or metadata.st_size != expected_size
    ):
        raise RuntimeError


def _remove_only_created_identity(
    *,
    parent: Path,
    parent_descriptor: int | None,
    name: str,
    identity: tuple[int, int] | None,
) -> None:
    if identity is None:
        return
    cleanup_descriptor = parent_descriptor
    opened_for_cleanup = False
    if cleanup_descriptor is None:
        try:
            expected = _safe_parent_metadata(parent)
            cleanup_descriptor = os.open(
                parent,
                os.O_RDONLY
                | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0),
            )
            opened_for_cleanup = True
            _require_same_safe_parent(cleanup_descriptor, expected)
        except OSError:
            return
    try:
        metadata = os.stat(
            name,
            dir_fd=cleanup_descriptor,
            follow_symlinks=False,
        )
        if (metadata.st_dev, metadata.st_ino) != identity:
            return
        os.unlink(name, dir_fd=cleanup_descriptor)
        with suppress(OSError):
            os.fsync(cleanup_descriptor)
    except OSError:
        return
    finally:
        if opened_for_cleanup:
            with suppress(OSError):
                os.close(cleanup_descriptor)


def _emit(
    stream: TextIO,
    payload: dict[str, object],
    *,
    exit_code: int,
) -> int:
    stream.write(
        json.dumps(
            payload,
            allow_nan=False,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )
    stream.flush()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
