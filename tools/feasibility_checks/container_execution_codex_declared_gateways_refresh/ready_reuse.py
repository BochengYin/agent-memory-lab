"""Explicit Codex v3 gate for a pre-enrolled project OAuth source."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainBackendFailed,
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainStore,
    ProjectOAuthKeychainStoreFailed,
)
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    MacOSProjectOAuthKeychainBackend,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
    build_project_oauth_source_runtime_configuration,
)

from .check import CHECK_NAME, PINNED_DOCKER_EXECUTABLE
from .ready_reuse_live_evidence import (
    CODEX_READY_REUSE_LIVE_RESULT_SCHEMA_VERSION,
)

LIVE_ACKNOWLEDGEMENT = "--acknowledge-real-codex-two-tool-free-model-turns-with-project-oauth-reuse"
PROJECT_OAUTH_HELPER_EXECUTABLE_ARGUMENT = "--project-oauth-helper-executable"
PROJECT_OAUTH_HELPER_CONTENT_SHA256_ARGUMENT = "--project-oauth-helper-content-sha256"
PROJECT_OAUTH_LOCK_ROOT_ARGUMENT = "--project-oauth-lock-root"
LIVE_SCHEMA_VERSION = CODEX_READY_REUSE_LIVE_RESULT_SCHEMA_VERSION


def main(argv: list[str] | None = None) -> int:
    """Admit the source and READY state before any Docker or artifact work."""

    arguments = sys.argv[1:] if argv is None else argv
    try:
        source = parse_live_arguments(arguments)
    except ValueError:
        return _emit_blocked("exact_live_acknowledgement_and_project_oauth_source_required")
    try:
        store = _build_project_store(source)
        readiness = store.require_ready(AgentProvider.CODEX)
    except ProjectOAuthKeychainStoreFailed as error:
        gate = (
            "project_oauth_credential_not_ready"
            if error.reason == "credential_not_enrolled"
            else "project_oauth_credential_state_uncertain"
        )
        return _emit_blocked(gate)
    except (ProjectOAuthKeychainBackendFailed, ProjectOAuthKeychainLeaseBusy):
        return _emit_blocked("project_oauth_ready_preflight_failed")
    except BaseException:
        return _emit_blocked("project_oauth_ready_preflight_failed")

    discovered_docker = shutil.which("docker")
    docker_executable = PINNED_DOCKER_EXECUTABLE
    if discovered_docker is None or not Path(docker_executable).is_absolute():
        return _emit_blocked("docker_cli_missing")
    return run_acknowledged(
        source=source,
        store=store,
        readiness=readiness,
        docker_executable=docker_executable,
    )


def parse_live_arguments(
    arguments: list[str],
) -> ProjectOAuthSourceRuntimeConfiguration:
    """Parse the one exact acknowledged source preimage."""

    if (
        type(arguments) is not list
        or len(arguments) != 7
        or arguments[0] != LIVE_ACKNOWLEDGEMENT
        or arguments[1] != PROJECT_OAUTH_HELPER_EXECUTABLE_ARGUMENT
        or arguments[3] != PROJECT_OAUTH_HELPER_CONTENT_SHA256_ARGUMENT
        or arguments[5] != PROJECT_OAUTH_LOCK_ROOT_ARGUMENT
        or any(type(value) is not str for value in arguments)
    ):
        raise ValueError("exact live arguments are required")
    try:
        return build_project_oauth_source_runtime_configuration(
            helper_executable=Path(arguments[2]),
            helper_content_sha256=arguments[4],
            lock_root=Path(arguments[6]),
        )
    except (TypeError, ValueError):
        raise ValueError("project OAuth source arguments are invalid") from None


def run_acknowledged(
    *,
    source: ProjectOAuthSourceRuntimeConfiguration,
    store: ProjectOAuthKeychainStore,
    readiness: object,
    docker_executable: str,
) -> int:
    """Run the admitted path; imported lazily after the READY barrier."""

    try:
        from .ready_reuse_runtime import (
            CodexReadyReuseRuntimeBlocked,
            execute_acknowledged_ready_reuse,
        )

        serialized = execute_acknowledged_ready_reuse(
            source=source,
            store=store,
            readiness=readiness,
            docker_executable=docker_executable,
        )
    except CodexReadyReuseRuntimeBlocked as error:
        return _emit_blocked(error.kind)
    except BaseException:
        return _emit(
            {
                "schema_version": LIVE_SCHEMA_VERSION,
                "check": CHECK_NAME,
                "status": "failed",
                "gate": "live_execution_failed",
            },
            1,
        )
    sys.stdout.write(serialized.decode("utf-8"))
    return 0


def _build_project_store(
    source: ProjectOAuthSourceRuntimeConfiguration,
) -> ProjectOAuthKeychainStore:
    return ProjectOAuthKeychainStore(
        backend=MacOSProjectOAuthKeychainBackend(
            helper_executable=source.helper_executable,
            helper_content_sha256=source.helper_content_sha256,
            lock_root=source.lock_root,
            platform=source.platform,
        )
    )


def _emit_blocked(gate: str) -> int:
    return _emit(
        {
            "schema_version": LIVE_SCHEMA_VERSION,
            "check": CHECK_NAME,
            "status": "blocked",
            "gate": gate,
        },
        2,
    )


def _emit(payload: dict[str, object], exit_code: int) -> int:
    print(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
