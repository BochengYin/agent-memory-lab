"""Enroll one provider once into the project-owned macOS Keychain source.

Importing this module performs no Keychain, Docker, OAuth, or UI operation.
The formal ``memorylab run`` command never imports or invokes this entrypoint.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TextIO

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainState,
    ProjectOAuthKeychainStore,
    ProjectOAuthKeychainStoreFailed,
)
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    MacOSProjectOAuthKeychainBackend,
)
from agent_memory_lab.implementations.authentication.project_oauth_enrollment import (
    ProjectOAuthEnrollmentExecutionReceipt,
    ProjectOAuthEnrollmentFailureKind,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    OfficialOAuthOperatorDiagnosticKind,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookLiveProvider,
    build_provider_live_request,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    build_provider_hook_probe_assets,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_live_adapter import (
    build_production_hook_isolation_plan,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_topology import (
    CredentialFreeProductionHookProviderRuntime,
    ProductionProjectOAuthEnrollmentBootstrap,
    ProjectOAuthEnrollmentCleanupDiagnostic,
)

ACKNOWLEDGEMENT = "--acknowledge-one-time-project-oauth-enrollment"
REPAIR_ACKNOWLEDGEMENT = "--acknowledge-repair-uncertain-project-oauth"
RESULT_SCHEMA_VERSION = "agent-memory-lab.project-oauth-enrollment-live/v2"


class EnrollmentStage(str, Enum):
    """Fixed, secret-free stages of one explicit enrollment."""

    TOPOLOGY = "topology"
    DECLARED_ROUTES = "declared_routes"
    OFFICIAL_LOGIN_AND_STABLE_SNAPSHOT = "official_login_and_stable_snapshot"
    REUSABLE_SOURCE_RECORD = "reusable_source_record"
    CLEANUP = "cleanup"


class EnrollmentStageStatus(str, Enum):
    """Closed stage status vocabulary emitted by the live command."""

    NOT_REACHED = "not_reached"
    PASSED = "passed"
    FAILED = "failed"


@dataclass(frozen=True)
class ProjectOAuthEnrollmentStageRecord:
    """One fixed stage result containing no provider output or credential."""

    stage: EnrollmentStage
    status: EnrollmentStageStatus

    def __post_init__(self) -> None:
        if (
            type(self.stage) is not EnrollmentStage
            or type(self.status) is not EnrollmentStageStatus
        ):
            raise ValueError("project OAuth enrollment stage record is invalid")


@dataclass(frozen=True)
class ProjectOAuthEnrollmentLiveResult:
    """Successful explicit-enrollment receipt plus its fixed stage records."""

    enrollment: ProjectOAuthEnrollmentExecutionReceipt
    stage_records: tuple[ProjectOAuthEnrollmentStageRecord, ...]

    def __post_init__(self) -> None:
        if type(self.enrollment) is not ProjectOAuthEnrollmentExecutionReceipt:
            raise ValueError("project OAuth enrollment receipt is invalid")
        _validate_stage_records(self.stage_records)
        if any(record.status is not EnrollmentStageStatus.PASSED for record in self.stage_records):
            raise ValueError("successful enrollment stages must all pass")


_STAGE_FAILURE_GATE = {
    EnrollmentStage.TOPOLOGY: "topology_open_failed",
    EnrollmentStage.DECLARED_ROUTES: "declared_routes_unproven",
    EnrollmentStage.OFFICIAL_LOGIN_AND_STABLE_SNAPSHOT: (
        "official_login_and_stable_snapshot_failed"
    ),
    EnrollmentStage.REUSABLE_SOURCE_RECORD: ("reusable_source_record_unproven"),
    EnrollmentStage.CLEANUP: "topology_cleanup_unproven",
}
_STAGE_BY_FAILURE_GATE = {gate: stage for stage, gate in _STAGE_FAILURE_GATE.items()}
_DEFAULT_FAILURE_KIND_BY_STAGE = {
    EnrollmentStage.TOPOLOGY: (ProjectOAuthEnrollmentFailureKind.TOPOLOGY_OPEN_FAILED),
    EnrollmentStage.DECLARED_ROUTES: (ProjectOAuthEnrollmentFailureKind.DECLARED_ROUTES_UNPROVEN),
    EnrollmentStage.OFFICIAL_LOGIN_AND_STABLE_SNAPSHOT: (
        ProjectOAuthEnrollmentFailureKind.UNEXPECTED_INTERNAL_FAILURE
    ),
    EnrollmentStage.REUSABLE_SOURCE_RECORD: (
        ProjectOAuthEnrollmentFailureKind.REUSABLE_SOURCE_RECORD_UNPROVEN
    ),
    EnrollmentStage.CLEANUP: ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN,
}
_OFFICIAL_FAILURE_KINDS = frozenset(
    {
        ProjectOAuthEnrollmentFailureKind.OAUTH_BOOTSTRAP_ACTIVATION_FAILED,
        ProjectOAuthEnrollmentFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED,
        ProjectOAuthEnrollmentFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE,
        ProjectOAuthEnrollmentFailureKind.EXPLICIT_USER_INTERACTION_FAILED,
        ProjectOAuthEnrollmentFailureKind.CREDENTIAL_CAPTURE_FAILED,
        ProjectOAuthEnrollmentFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
        ProjectOAuthEnrollmentFailureKind.CREDENTIAL_SCAN_FAILED,
        ProjectOAuthEnrollmentFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED,
        ProjectOAuthEnrollmentFailureKind.PROJECT_CREDENTIAL_PERSIST_FAILED,
        ProjectOAuthEnrollmentFailureKind.UNEXPECTED_INTERNAL_FAILURE,
    }
)
_FAILURE_KINDS_BY_STAGE = {
    EnrollmentStage.TOPOLOGY: frozenset({ProjectOAuthEnrollmentFailureKind.TOPOLOGY_OPEN_FAILED}),
    EnrollmentStage.DECLARED_ROUTES: frozenset(
        {ProjectOAuthEnrollmentFailureKind.DECLARED_ROUTES_UNPROVEN}
    ),
    EnrollmentStage.OFFICIAL_LOGIN_AND_STABLE_SNAPSHOT: (_OFFICIAL_FAILURE_KINDS),
    EnrollmentStage.REUSABLE_SOURCE_RECORD: frozenset(
        {ProjectOAuthEnrollmentFailureKind.REUSABLE_SOURCE_RECORD_UNPROVEN}
    ),
    EnrollmentStage.CLEANUP: frozenset({ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN}),
}


class ProjectOAuthEnrollmentLiveFailed(RuntimeError):
    """A fixed failure gate plus complete secret-free stage records."""

    def __init__(
        self,
        *,
        gate: str,
        stage_records: tuple[ProjectOAuthEnrollmentStageRecord, ...],
        failure_kind: ProjectOAuthEnrollmentFailureKind | None = None,
        operator_diagnostic_kind: OfficialOAuthOperatorDiagnosticKind | None = None,
        cleanup_diagnostic: ProjectOAuthEnrollmentCleanupDiagnostic | None = None,
    ) -> None:
        if gate not in frozenset(_STAGE_FAILURE_GATE.values()):
            raise ValueError("project OAuth enrollment failure gate is invalid")
        _validate_stage_records(stage_records)
        if not any(record.status is EnrollmentStageStatus.FAILED for record in stage_records):
            raise ValueError("failed enrollment must contain a failed stage")
        failed_stage = _STAGE_BY_FAILURE_GATE[gate]
        if (
            next(record.status for record in stage_records if record.stage is failed_stage)
            is not EnrollmentStageStatus.FAILED
        ):
            raise ValueError("project OAuth enrollment failure gate contradicts stages")
        selected_failure_kind = (
            _DEFAULT_FAILURE_KIND_BY_STAGE[failed_stage] if failure_kind is None else failure_kind
        )
        if (
            type(selected_failure_kind) is not ProjectOAuthEnrollmentFailureKind
            or selected_failure_kind not in _FAILURE_KINDS_BY_STAGE[failed_stage]
        ):
            raise ValueError("project OAuth enrollment failure kind contradicts stages")
        if (
            operator_diagnostic_kind is not None
            and type(operator_diagnostic_kind) is not OfficialOAuthOperatorDiagnosticKind
        ):
            raise TypeError(
                "operator_diagnostic_kind must be an OfficialOAuthOperatorDiagnosticKind or None"
            )
        if operator_diagnostic_kind is not None and (
            failed_stage is not EnrollmentStage.OFFICIAL_LOGIN_AND_STABLE_SNAPSHOT
            or selected_failure_kind is ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN
        ):
            raise ValueError("operator diagnostic contradicts the authoritative failure")
        if (
            cleanup_diagnostic is not None
            and type(cleanup_diagnostic) is not ProjectOAuthEnrollmentCleanupDiagnostic
        ):
            raise TypeError(
                "cleanup_diagnostic must be ProjectOAuthEnrollmentCleanupDiagnostic or None"
            )
        if cleanup_diagnostic is not None and (
            failed_stage is not EnrollmentStage.CLEANUP
            or selected_failure_kind is not ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN
        ):
            raise ValueError("cleanup diagnostic contradicts the authoritative failure")
        self.gate = gate
        self.failure_kind = selected_failure_kind
        self.operator_diagnostic_kind = operator_diagnostic_kind
        self.cleanup_diagnostic = cleanup_diagnostic
        self.stage_records = stage_records
        super().__init__(gate)


StoreBuilder = Callable[[Path, str, Path], ProjectOAuthKeychainStore]
EnrollmentRunner = Callable[
    [AgentProvider, ProjectOAuthKeychainStore],
    ProjectOAuthEnrollmentLiveResult,
]


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO = sys.stdout,
    operator_stderr: TextIO = sys.stderr,
    store_builder: StoreBuilder | None = None,
    enrollment_runner: EnrollmentRunner | None = None,
) -> int:
    """Preflight READY, otherwise run exactly one explicit disposable login."""

    arguments = _parser().parse_args(argv)
    if arguments.acknowledge is not True:
        return _emit(
            stdout,
            {
                "schema_version": RESULT_SCHEMA_VERSION,
                "status": "blocked",
                "gate": "exact_enrollment_acknowledgement_required",
            },
            2,
        )
    provider = AgentProvider(arguments.provider)
    try:
        store = (store_builder or _build_store)(
            arguments.helper_executable,
            arguments.helper_content_sha256,
            arguments.lock_root,
        )
        try:
            ready = store.require_ready(provider)
        except ProjectOAuthKeychainStoreFailed as error:
            missing = error.reason == "credential_not_enrolled"
            repairing = (
                error.reason == "credential_state_uncertain"
                and arguments.acknowledge_repair is True
            )
            if arguments.acknowledge_repair is True and missing:
                return _emit(
                    stdout,
                    {
                        "schema_version": RESULT_SCHEMA_VERSION,
                        "provider": provider.value,
                        "status": "blocked",
                        "gate": "repair_requires_uncertain_state",
                    },
                    2,
                )
            if not missing and not repairing:
                return _emit(
                    stdout,
                    {
                        "schema_version": RESULT_SCHEMA_VERSION,
                        "provider": provider.value,
                        "status": "blocked",
                        "gate": error.reason,
                    },
                    2,
                )
        else:
            return _emit(
                stdout,
                {
                    "schema_version": RESULT_SCHEMA_VERSION,
                    "provider": provider.value,
                    "status": "ready_reused",
                    "state": ready.state.value,
                    "generation": ready.generation,
                    "explicit_user_interaction": False,
                },
                0,
            )
        result = (enrollment_runner or _run_production_enrollment)(
            provider,
            store,
        )
        if type(result) is not ProjectOAuthEnrollmentLiveResult:
            raise RuntimeError("project OAuth enrollment result is invalid")
        receipt = result.enrollment
        if (
            type(receipt) is not ProjectOAuthEnrollmentExecutionReceipt
            or receipt.provider is not provider
            or receipt.state is not ProjectOAuthKeychainState.READY
            or receipt.credential_container_destruction_proven is not True
        ):
            raise RuntimeError("project OAuth enrollment evidence is incomplete")
    except ProjectOAuthEnrollmentLiveFailed as error:
        status = _emit(
            stdout,
            {
                "schema_version": RESULT_SCHEMA_VERSION,
                "provider": provider.value,
                "status": "failed",
                "gate": error.gate,
                "failure_kind": error.failure_kind.value,
                "stages": _serialize_stage_records(error.stage_records),
            },
            1,
        )
        if error.operator_diagnostic_kind is not None:
            _emit_operator_diagnostic(
                operator_stderr,
                error.operator_diagnostic_kind,
            )
        if error.cleanup_diagnostic is not None:
            _emit_cleanup_diagnostic(
                operator_stderr,
                error.cleanup_diagnostic,
            )
        return status
    except BaseException:
        return _emit(
            stdout,
            {
                "schema_version": RESULT_SCHEMA_VERSION,
                "provider": provider.value,
                "status": "failed",
                "gate": "project_oauth_enrollment_failed",
                "failure_kind": (
                    ProjectOAuthEnrollmentFailureKind.UNEXPECTED_INTERNAL_FAILURE.value
                ),
            },
            1,
        )
    return _emit(
        stdout,
        {
            "schema_version": RESULT_SCHEMA_VERSION,
            "provider": provider.value,
            "status": ("repaired" if arguments.acknowledge_repair is True else "enrolled"),
            "state": receipt.state.value,
            "generation": receipt.generation,
            "explicit_user_interaction": receipt.explicit_user_interaction,
            "credential_container_destruction_proven": (
                receipt.credential_container_destruction_proven
            ),
            "ambient_provider_credential_source_read": (
                receipt.ambient_provider_credential_source_read
            ),
            "host_credential_source_mounted": (receipt.host_credential_source_mounted),
            "project_credential_source_persisted": (receipt.project_credential_source_persisted),
            "raw_credential_values_persisted_in_run_artifacts": (
                receipt.raw_credential_values_persisted_in_run_artifacts
            ),
            "raw_process_output_persisted": receipt.raw_process_output_persisted,
            "bounded_secret_buffers_cleared": (receipt.bounded_secret_buffers_cleared),
            "official_profile_contract_id": (receipt.official_profile_contract_id),
            "official_profile_content_sha256": (receipt.official_profile_content_sha256),
            "project_profile_contract_id": receipt.project_profile_contract_id,
            "project_profile_content_sha256": (receipt.project_profile_content_sha256),
            "stages": _serialize_stage_records(result.stage_records),
        },
        0,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="project-oauth-enroll",
        description=(
            "Explicitly enroll one reusable project OAuth credential; "
            "subsequent formal runs only preflight and reuse READY."
        ),
    )
    parser.add_argument(
        ACKNOWLEDGEMENT,
        dest="acknowledge",
        action="store_true",
    )
    parser.add_argument(
        REPAIR_ACKNOWLEDGEMENT,
        dest="acknowledge_repair",
        action="store_true",
        help=("explicitly replace only an UNCERTAIN project item after a fresh disposable login"),
    )
    parser.add_argument(
        "--provider",
        choices=tuple(provider.value for provider in AgentProvider),
        required=True,
    )
    parser.add_argument("--helper-executable", type=Path, required=True)
    parser.add_argument("--helper-content-sha256", required=True)
    parser.add_argument("--lock-root", type=Path, required=True)
    return parser


def _build_store(
    helper_executable: Path,
    helper_content_sha256: str,
    lock_root: Path,
) -> ProjectOAuthKeychainStore:
    return ProjectOAuthKeychainStore(
        backend=MacOSProjectOAuthKeychainBackend(
            helper_executable=helper_executable,
            helper_content_sha256=helper_content_sha256,
            lock_root=lock_root,
            platform=sys.platform,
        )
    )


def _run_production_enrollment(
    provider: AgentProvider,
    store: ProjectOAuthKeychainStore,
) -> ProjectOAuthEnrollmentLiveResult:
    hook_provider = (
        HookLiveProvider.CLAUDE if provider is AgentProvider.CLAUDE_CODE else HookLiveProvider.CODEX
    )
    bootstrap = ProductionProjectOAuthEnrollmentBootstrap(
        project_store=store,
    )
    runtime = CredentialFreeProductionHookProviderRuntime(
        provider=hook_provider,
        oauth_bootstrap=bootstrap,
    )
    return execute_enrollment_stages(
        provider=provider,
        store=store,
        runtime=runtime,
        record_source=bootstrap,
    )


def execute_enrollment_stages(
    *,
    provider: AgentProvider,
    store: ProjectOAuthKeychainStore,
    runtime: object,
    record_source: object,
) -> ProjectOAuthEnrollmentLiveResult:
    """Execute and diagnose the fixed production enrollment stages."""

    if type(provider) is not AgentProvider:
        raise TypeError("provider must be an AgentProvider")
    if type(store) is not ProjectOAuthKeychainStore:
        raise TypeError("store must be a ProjectOAuthKeychainStore")
    if not all(
        callable(getattr(runtime, method_name, None))
        for method_name in (
            "open",
            "prove_declared_routes",
            "bootstrap_official_user_assisted",
            "close_resources",
        )
    ):
        raise TypeError("runtime must implement the enrollment runtime seam")
    hook_provider = (
        HookLiveProvider.CLAUDE if provider is AgentProvider.CLAUDE_CODE else HookLiveProvider.CODEX
    )
    statuses = {stage: EnrollmentStageStatus.NOT_REACHED for stage in EnrollmentStage}
    primary_failure_gate: str | None = None
    primary_failure_kind: ProjectOAuthEnrollmentFailureKind | None = None
    primary_operator_diagnostic_kind: OfficialOAuthOperatorDiagnosticKind | None = None
    cleanup_diagnostic: ProjectOAuthEnrollmentCleanupDiagnostic | None = None
    bootstrap_cleanup_unproven = False
    receipt: ProjectOAuthEnrollmentExecutionReceipt | None = None
    current_stage = EnrollmentStage.TOPOLOGY
    try:
        runtime.open(
            request=build_provider_live_request(hook_provider),
            probe_assets=build_provider_hook_probe_assets(hook_provider.value),
            isolation_plan=build_production_hook_isolation_plan(),
        )
        statuses[current_stage] = EnrollmentStageStatus.PASSED
        current_stage = EnrollmentStage.DECLARED_ROUTES
        if runtime.prove_declared_routes() is not True:
            raise RuntimeError
        statuses[current_stage] = EnrollmentStageStatus.PASSED
        current_stage = EnrollmentStage.OFFICIAL_LOGIN_AND_STABLE_SNAPSHOT
        if runtime.bootstrap_official_user_assisted() is not True:
            raise RuntimeError
        statuses[current_stage] = EnrollmentStageStatus.PASSED
        current_stage = EnrollmentStage.REUSABLE_SOURCE_RECORD
        record = getattr(record_source, "record", None)
        receipt = getattr(record, "enrollment", None)
        if (
            type(receipt) is not ProjectOAuthEnrollmentExecutionReceipt
            or receipt.provider is not provider
            or receipt.state is not ProjectOAuthKeychainState.READY
            or receipt.credential_container_destruction_proven is not True
        ):
            raise RuntimeError
        statuses[current_stage] = EnrollmentStageStatus.PASSED
    except BaseException:
        statuses[current_stage] = EnrollmentStageStatus.FAILED
        primary_failure_gate = _STAGE_FAILURE_GATE[current_stage]
        if current_stage is EnrollmentStage.OFFICIAL_LOGIN_AND_STABLE_SNAPSHOT:
            observed_failure_kind = getattr(
                record_source,
                "failure_kind",
                None,
            )
            primary_failure_kind = (
                observed_failure_kind
                if type(observed_failure_kind) is ProjectOAuthEnrollmentFailureKind
                else ProjectOAuthEnrollmentFailureKind.UNEXPECTED_INTERNAL_FAILURE
            )
            observed_operator_diagnostic_kind = getattr(
                record_source,
                "operator_diagnostic_kind",
                None,
            )
            primary_operator_diagnostic_kind = (
                observed_operator_diagnostic_kind
                if type(observed_operator_diagnostic_kind) is OfficialOAuthOperatorDiagnosticKind
                else None
            )
            bootstrap_cleanup_unproven = (
                primary_failure_kind is ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN
            )
            observed_cleanup_diagnostic = getattr(
                record_source,
                "cleanup_diagnostic",
                None,
            )
            cleanup_diagnostic = (
                observed_cleanup_diagnostic
                if type(observed_cleanup_diagnostic) is ProjectOAuthEnrollmentCleanupDiagnostic
                else None
            )
        else:
            primary_failure_kind = _DEFAULT_FAILURE_KIND_BY_STAGE[current_stage]
    cleanup_proven = False
    try:
        cleanup_proven = runtime.close_resources() is True
    except BaseException:
        cleanup_proven = False
    cleanup_proven = cleanup_proven and not bootstrap_cleanup_unproven
    statuses[EnrollmentStage.CLEANUP] = (
        EnrollmentStageStatus.PASSED if cleanup_proven else EnrollmentStageStatus.FAILED
    )
    if primary_failure_gate is not None or not cleanup_proven:
        ready_revoked = _ensure_failed_enrollment_is_not_ready(
            provider=provider,
            store=store,
        )
        if not ready_revoked:
            cleanup_proven = False
            statuses[EnrollmentStage.CLEANUP] = EnrollmentStageStatus.FAILED
        raise ProjectOAuthEnrollmentLiveFailed(
            gate=(
                _STAGE_FAILURE_GATE[EnrollmentStage.CLEANUP]
                if not cleanup_proven
                else primary_failure_gate
            ),
            failure_kind=(
                ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN
                if not cleanup_proven
                else primary_failure_kind
            ),
            operator_diagnostic_kind=(primary_operator_diagnostic_kind if cleanup_proven else None),
            cleanup_diagnostic=(cleanup_diagnostic if not cleanup_proven else None),
            stage_records=_build_stage_records(statuses),
        ) from None
    if receipt is None:
        raise AssertionError("successful enrollment omitted its receipt")
    return ProjectOAuthEnrollmentLiveResult(
        enrollment=receipt,
        stage_records=_build_stage_records(statuses),
    )


def _ensure_failed_enrollment_is_not_ready(
    *,
    provider: AgentProvider,
    store: ProjectOAuthKeychainStore,
) -> bool:
    try:
        lease = store.acquire(provider)
    except ProjectOAuthKeychainStoreFailed as error:
        return error.reason in {
            "credential_not_enrolled",
            "credential_state_uncertain",
        }
    except ProjectOAuthKeychainLeaseBusy:
        return False
    except BaseException:
        return False
    try:
        lease.abandon()
    except BaseException:
        return False
    return True


def _build_stage_records(
    statuses: dict[EnrollmentStage, EnrollmentStageStatus],
) -> tuple[ProjectOAuthEnrollmentStageRecord, ...]:
    return tuple(
        ProjectOAuthEnrollmentStageRecord(
            stage=stage,
            status=statuses[stage],
        )
        for stage in EnrollmentStage
    )


def _validate_stage_records(
    records: tuple[ProjectOAuthEnrollmentStageRecord, ...],
) -> None:
    if (
        type(records) is not tuple
        or any(type(record) is not ProjectOAuthEnrollmentStageRecord for record in records)
        or tuple(record.stage for record in records) != tuple(EnrollmentStage)
    ):
        raise ValueError("project OAuth enrollment stage records are invalid")


def _serialize_stage_records(
    records: tuple[ProjectOAuthEnrollmentStageRecord, ...],
) -> list[dict[str, str]]:
    return [
        {
            "stage": record.stage.value,
            "status": record.status.value,
        }
        for record in records
    ]


def _emit(stdout: TextIO, payload: dict[str, object], status: int) -> int:
    stdout.write(
        json.dumps(
            payload,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )
    return status


def _emit_operator_diagnostic(
    operator_stderr: TextIO,
    diagnostic_kind: OfficialOAuthOperatorDiagnosticKind,
) -> None:
    if type(diagnostic_kind) is not OfficialOAuthOperatorDiagnosticKind:
        raise TypeError("diagnostic_kind must be an OfficialOAuthOperatorDiagnosticKind")
    operator_stderr.write(f"operator_diagnostic={diagnostic_kind.value}\n")


def _emit_cleanup_diagnostic(
    operator_stderr: TextIO,
    diagnostic: ProjectOAuthEnrollmentCleanupDiagnostic,
) -> None:
    if type(diagnostic) is not ProjectOAuthEnrollmentCleanupDiagnostic:
        raise TypeError("diagnostic must be a ProjectOAuthEnrollmentCleanupDiagnostic")
    operator_stderr.write(
        "cleanup_diagnostic="
        + json.dumps(
            diagnostic.canonical_payload,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )


if __name__ == "__main__":
    raise SystemExit(main())
