from __future__ import annotations

import io
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.official_oauth import (
    CLAUDE_SUBSCRIPTION_SCOPES,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ClaudeProjectOAuthEnrollment,
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainStore,
    ProjectOAuthKeychainStoreFailed,
)
from agent_memory_lab.implementations.authentication.project_oauth_enrollment import (
    ProjectOAuthEnrollmentFailureKind,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    OfficialOAuthOperatorDiagnosticKind,
)
from tests.unit.test_project_oauth_enrollment import (
    _EnrollmentExportTransport,
    _executor,
    _OfficialTransport,
    _target,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_topology import (
    ProjectOAuthEnrollmentBootstrapCloseOperation,
    ProjectOAuthEnrollmentBootstrapCloseStatus,
    ProjectOAuthEnrollmentCleanupDiagnostic,
    _project_oauth_enrollment_failure_kind,
    _project_oauth_enrollment_operator_diagnostic_kind,
)
from tools.feasibility_checks.project_oauth_enrollment.live_enroll import (
    ACKNOWLEDGEMENT,
    REPAIR_ACKNOWLEDGEMENT,
    RESULT_SCHEMA_VERSION,
    EnrollmentStage,
    EnrollmentStageStatus,
    ProjectOAuthEnrollmentLiveFailed,
    ProjectOAuthEnrollmentLiveResult,
    ProjectOAuthEnrollmentStageRecord,
    execute_enrollment_stages,
    main,
)

_HELPER_PATH = Path("/Users/test/.agent-memory-lab/oauth/bin/agent-memory-lab-oauth-keychain")
_LOCK_ROOT = Path("/Users/test/.agent-memory-lab/oauth/locks")


def test_cleanup_diagnostic_is_fixed_secret_free_evidence() -> None:
    diagnostic = ProjectOAuthEnrollmentCleanupDiagnostic(
        credential_container_absence_proven=True,
        bootstrap_close_status=(ProjectOAuthEnrollmentBootstrapCloseStatus.PARTIAL),
        bootstrap_close_failed_operation=(
            ProjectOAuthEnrollmentBootstrapCloseOperation.DRAIN_STREAMS
        ),
    )

    assert diagnostic.canonical_payload == {
        "bootstrap_close_failed_operation": "bootstrap_drain_streams",
        "bootstrap_close_status": "partial",
        "credential_container_absence_proven": True,
    }
    assert "provider-output-must-never-appear" not in repr(diagnostic)


def test_cleanup_diagnostic_requires_one_exact_partial_operation() -> None:
    with pytest.raises(
        ValueError,
        match=r"\Apartial bootstrap close diagnostic requires one failed operation\Z",
    ):
        ProjectOAuthEnrollmentCleanupDiagnostic(
            credential_container_absence_proven=True,
            bootstrap_close_status=(ProjectOAuthEnrollmentBootstrapCloseStatus.PARTIAL),
            bootstrap_close_failed_operation=None,
        )


def test_live_cleanup_failure_emits_only_the_fixed_cleanup_diagnostic() -> None:
    store = _store()
    output = io.StringIO()
    operator_output = io.StringIO()
    diagnostic = ProjectOAuthEnrollmentCleanupDiagnostic(
        credential_container_absence_proven=False,
        bootstrap_close_status=(ProjectOAuthEnrollmentBootstrapCloseStatus.CLOSED),
        bootstrap_close_failed_operation=None,
    )

    def fail_with_cleanup_diagnostic(*_arguments: object) -> object:
        raise ProjectOAuthEnrollmentLiveFailed(
            gate="topology_cleanup_unproven",
            failure_kind=ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN,
            cleanup_diagnostic=diagnostic,
            stage_records=_expected_stage_records(
                topology=EnrollmentStageStatus.PASSED,
                declared_routes=EnrollmentStageStatus.PASSED,
                official_login_and_stable_snapshot=EnrollmentStageStatus.FAILED,
                reusable_source_record=EnrollmentStageStatus.NOT_REACHED,
                cleanup=EnrollmentStageStatus.FAILED,
            ),
        )

    status = main(
        _arguments(provider=AgentProvider.CODEX),
        stdout=output,
        operator_stderr=operator_output,
        store_builder=lambda *_arguments: store,
        enrollment_runner=fail_with_cleanup_diagnostic,
    )

    assert status == 1
    assert json.loads(output.getvalue())["failure_kind"] == "cleanup_unproven"
    assert operator_output.getvalue() == (
        "cleanup_diagnostic="
        '{"bootstrap_close_failed_operation":null,'
        '"bootstrap_close_status":"closed",'
        '"credential_container_absence_proven":false}\n'
    )


@pytest.mark.parametrize("exception_type", (TimeoutError, OSError))
def test_unclassified_system_error_never_falls_back_to_broad_credential_capture(
    exception_type: type[BaseException],
) -> None:
    error = exception_type("synthetic-provider-output-must-never-appear")

    assert (
        _project_oauth_enrollment_failure_kind(error)
        is ProjectOAuthEnrollmentFailureKind.UNEXPECTED_INTERNAL_FAILURE
    )


def test_legacy_broad_docker_failure_never_reaches_current_enrollment_stage() -> None:
    error = OfficialOAuthDockerTransportFailed(
        OfficialOAuthDockerFailureKind.CREDENTIAL_CAPTURE_FAILED
    )

    assert (
        _project_oauth_enrollment_failure_kind(error)
        is ProjectOAuthEnrollmentFailureKind.UNEXPECTED_INTERNAL_FAILURE
    )


def test_stable_snapshot_docker_failure_maps_to_the_matching_enrollment_kind() -> None:
    error = OfficialOAuthDockerTransportFailed(
        OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED
    )

    assert (
        _project_oauth_enrollment_failure_kind(error)
        is ProjectOAuthEnrollmentFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED
    )


def test_only_a_typed_operator_diagnostic_crosses_the_topology_seam() -> None:
    sensitive_exception_text = "synthetic-secret-must-never-appear"
    error = OfficialOAuthDockerTransportFailed(
        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
        operator_diagnostic_kind=(OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO),
    )

    assert (
        _project_oauth_enrollment_operator_diagnostic_kind(error)
        is OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO
    )
    assert sensitive_exception_text not in repr(
        _project_oauth_enrollment_operator_diagnostic_kind(error)
    )
    assert (
        _project_oauth_enrollment_operator_diagnostic_kind(RuntimeError(sensitive_exception_text))
        is None
    )


def test_credential_scan_diagnostic_crosses_the_topology_seam_without_raw_detail() -> None:
    sensitive_provider_text = "synthetic-scanner-detail-must-never-appear"
    error = OfficialOAuthDockerTransportFailed(
        OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
        operator_diagnostic_kind=(
            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROVIDER_SEMANTICS_REJECTED
        ),
    )

    diagnostic = _project_oauth_enrollment_operator_diagnostic_kind(error)

    assert (
        diagnostic
        is OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROVIDER_SEMANTICS_REJECTED
    )
    assert sensitive_provider_text not in repr(diagnostic)


@dataclass
class _StoredItem:
    value: bytearray


class _Transaction:
    def __init__(self, backend: _Backend, location: object) -> None:
        self._backend = backend
        self._location = location
        self._closed = False

    def read(
        self,
        *,
        maximum_bytes: int,
        absolute_deadline_monotonic: float | None = None,
    ) -> bytearray | None:
        del absolute_deadline_monotonic
        item = self._backend.items.get(self._location)
        if item is None:
            return None
        assert len(item.value) <= maximum_bytes
        return bytearray(item.value)

    def create(self, value: bytearray) -> None:
        assert self._location not in self._backend.items
        self._backend.items[self._location] = _StoredItem(bytearray(value))

    def replace(
        self,
        value: bytearray,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> None:
        del absolute_deadline_monotonic
        assert self._location in self._backend.items
        self._backend.items[self._location] = _StoredItem(bytearray(value))

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._backend.locked = False


class _Backend:
    def __init__(self) -> None:
        self.items: dict[object, _StoredItem] = {}
        self.locked = False

    def open_exclusive(self, *, location: object) -> _Transaction:
        if self.locked:
            raise ProjectOAuthKeychainLeaseBusy()
        self.locked = True
        return _Transaction(self, location)


def test_missing_acknowledgement_stops_before_keychain_docker_or_ui() -> None:
    output = io.StringIO()
    store_calls: list[bool] = []

    status = main(
        _arguments(provider=AgentProvider.CLAUDE_CODE, acknowledge=False),
        stdout=output,
        store_builder=lambda *_arguments: store_calls.append(True) or _store(),
        enrollment_runner=lambda *_arguments: (_ for _ in ()).throw(
            AssertionError("enrollment must not start")
        ),
    )

    assert status == 2
    assert store_calls == []
    assert json.loads(output.getvalue()) == {
        "schema_version": RESULT_SCHEMA_VERSION,
        "status": "blocked",
        "gate": "exact_enrollment_acknowledgement_required",
    }


def test_ready_item_is_reused_without_docker_or_user_interaction() -> None:
    store = _store()
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-ready-refresh-token-0001"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    output = io.StringIO()

    status = main(
        _arguments(provider=AgentProvider.CLAUDE_CODE),
        stdout=output,
        store_builder=lambda *_arguments: store,
        enrollment_runner=lambda *_arguments: (_ for _ in ()).throw(
            AssertionError("READY must not start Docker or UI")
        ),
    )

    assert status == 0
    assert json.loads(output.getvalue()) == {
        "schema_version": RESULT_SCHEMA_VERSION,
        "provider": AgentProvider.CLAUDE_CODE.value,
        "status": "ready_reused",
        "state": "READY",
        "generation": 1,
        "explicit_user_interaction": False,
    }


def test_missing_item_enrolls_once_then_the_next_invocation_reuses_ready() -> None:
    store = _store()
    output = io.StringIO()
    enrollment_calls: list[AgentProvider] = []
    refresh = b"synthetic-enrollment-refresh-token-0001"

    def enroll(provider: AgentProvider, selected_store: ProjectOAuthKeychainStore):
        enrollment_calls.append(provider)
        return _passed_live_result(
            _executor(
                provider=provider,
                store=selected_store,
                official_transport=_OfficialTransport((refresh,)),
                enrollment_export_transport=_EnrollmentExportTransport(
                    values=(refresh,),
                    payload=refresh,
                ),
            ).enroll(
                target=_target(provider),
                destroy_credential_container=lambda _timeout: True,
                work_timeout_seconds=60.0,
                cleanup_timeout_seconds=15.0,
            )
        )

    first = main(
        _arguments(provider=AgentProvider.CLAUDE_CODE),
        stdout=output,
        store_builder=lambda *_arguments: store,
        enrollment_runner=enroll,
    )
    first_result = json.loads(output.getvalue())
    output.seek(0)
    output.truncate()
    second = main(
        _arguments(provider=AgentProvider.CLAUDE_CODE),
        stdout=output,
        store_builder=lambda *_arguments: store,
        enrollment_runner=lambda *_arguments: (_ for _ in ()).throw(
            AssertionError("second invocation must reuse READY")
        ),
    )

    assert first == 0
    assert first_result["status"] == "enrolled"
    assert first_result["state"] == "READY"
    assert first_result["explicit_user_interaction"] is True
    assert first_result["credential_container_destruction_proven"] is True
    assert first_result["stages"] == [
        {"stage": record.stage.value, "status": record.status.value}
        for record in _expected_stage_records(
            topology=EnrollmentStageStatus.PASSED,
            declared_routes=EnrollmentStageStatus.PASSED,
            official_login_and_stable_snapshot=EnrollmentStageStatus.PASSED,
            reusable_source_record=EnrollmentStageStatus.PASSED,
            cleanup=EnrollmentStageStatus.PASSED,
        )
    ]
    assert refresh.decode() not in json.dumps(first_result)
    assert second == 0
    assert json.loads(output.getvalue())["status"] == "ready_reused"
    assert enrollment_calls == [AgentProvider.CLAUDE_CODE]


def test_enrollment_result_emits_fixed_secret_free_stage_records() -> None:
    store = _store()
    refresh = b"synthetic-enrollment-stage-refresh-token-0001"
    record_source = SimpleNamespace(record=None)

    def bootstrap() -> bool:
        record_source.record = SimpleNamespace(
            enrollment=_enroll_synthetic_claude(store=store, refresh=refresh)
        )
        return True

    result = execute_enrollment_stages(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        runtime=_Runtime(
            declared_routes_proven=True,
            bootstrap=bootstrap,
            cleanup_proven=True,
        ),
        record_source=record_source,
    )

    assert result.stage_records == _expected_stage_records(
        topology=EnrollmentStageStatus.PASSED,
        declared_routes=EnrollmentStageStatus.PASSED,
        official_login_and_stable_snapshot=EnrollmentStageStatus.PASSED,
        reusable_source_record=EnrollmentStageStatus.PASSED,
        cleanup=EnrollmentStageStatus.PASSED,
    )
    assert refresh.decode() not in repr(result)


def test_declared_route_failure_stops_before_login_but_still_cleans_up() -> None:
    login_calls: list[bool] = []

    with pytest.raises(ProjectOAuthEnrollmentLiveFailed) as raised:
        execute_enrollment_stages(
            provider=AgentProvider.CLAUDE_CODE,
            store=_store(),
            runtime=_Runtime(
                declared_routes_proven=False,
                bootstrap=lambda: login_calls.append(True) or True,
                cleanup_proven=True,
            ),
            record_source=SimpleNamespace(record=None),
        )

    assert raised.value.gate == "declared_routes_unproven"
    assert raised.value.stage_records == _expected_stage_records(
        topology=EnrollmentStageStatus.PASSED,
        declared_routes=EnrollmentStageStatus.FAILED,
        official_login_and_stable_snapshot=EnrollmentStageStatus.NOT_REACHED,
        reusable_source_record=EnrollmentStageStatus.NOT_REACHED,
        cleanup=EnrollmentStageStatus.PASSED,
    )
    assert login_calls == []


def test_official_failure_retains_only_one_closed_secret_free_failure_kind() -> None:
    record_source = SimpleNamespace(
        record=None,
        failure_kind=(ProjectOAuthEnrollmentFailureKind.EXPLICIT_USER_INTERACTION_FAILED),
    )

    with pytest.raises(ProjectOAuthEnrollmentLiveFailed) as raised:
        execute_enrollment_stages(
            provider=AgentProvider.CLAUDE_CODE,
            store=_store(),
            runtime=_Runtime(
                declared_routes_proven=True,
                bootstrap=lambda: False,
                cleanup_proven=True,
            ),
            record_source=record_source,
        )

    assert raised.value.gate == "official_login_and_stable_snapshot_failed"
    assert (
        raised.value.failure_kind
        is ProjectOAuthEnrollmentFailureKind.EXPLICIT_USER_INTERACTION_FAILED
    )
    assert "provider-output-must-never-appear" not in repr(raised.value)


def test_official_failure_retains_one_typed_operator_diagnostic() -> None:
    record_source = SimpleNamespace(
        record=None,
        failure_kind=(ProjectOAuthEnrollmentFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED),
        operator_diagnostic_kind=(OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO),
    )

    with pytest.raises(ProjectOAuthEnrollmentLiveFailed) as raised:
        execute_enrollment_stages(
            provider=AgentProvider.CLAUDE_CODE,
            store=_store(),
            runtime=_Runtime(
                declared_routes_proven=True,
                bootstrap=lambda: False,
                cleanup_proven=True,
            ),
            record_source=record_source,
        )

    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO
    )


def test_cleanup_failure_outranks_primary_failure_and_revokes_new_ready() -> None:
    store = _store()
    refresh = b"synthetic-primary-and-cleanup-failure-refresh-token"
    record_source = SimpleNamespace(record=None)

    def persist_then_fail() -> bool:
        _enroll_synthetic_claude(store=store, refresh=refresh)
        return False

    with pytest.raises(ProjectOAuthEnrollmentLiveFailed) as raised:
        execute_enrollment_stages(
            provider=AgentProvider.CLAUDE_CODE,
            store=store,
            runtime=_Runtime(
                declared_routes_proven=True,
                bootstrap=persist_then_fail,
                cleanup_proven=False,
            ),
            record_source=record_source,
        )

    assert raised.value.gate == "topology_cleanup_unproven"
    assert raised.value.failure_kind is ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN
    assert raised.value.stage_records == _expected_stage_records(
        topology=EnrollmentStageStatus.PASSED,
        declared_routes=EnrollmentStageStatus.PASSED,
        official_login_and_stable_snapshot=EnrollmentStageStatus.FAILED,
        reusable_source_record=EnrollmentStageStatus.NOT_REACHED,
        cleanup=EnrollmentStageStatus.FAILED,
    )
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)
    assert refresh.decode() not in repr(raised.value)


@pytest.mark.parametrize(
    ("failure_kind", "diagnostic_kind"),
    (
        (
            ProjectOAuthEnrollmentFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO,
        ),
        (
            ProjectOAuthEnrollmentFailureKind.CREDENTIAL_SCAN_FAILED,
            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROVIDER_SEMANTICS_REJECTED,
        ),
    ),
)
def test_cleanup_failure_discards_the_earlier_operator_diagnostic(
    failure_kind: ProjectOAuthEnrollmentFailureKind,
    diagnostic_kind: OfficialOAuthOperatorDiagnosticKind,
) -> None:
    record_source = SimpleNamespace(
        record=None,
        failure_kind=failure_kind,
        operator_diagnostic_kind=diagnostic_kind,
    )

    with pytest.raises(ProjectOAuthEnrollmentLiveFailed) as raised:
        execute_enrollment_stages(
            provider=AgentProvider.CLAUDE_CODE,
            store=_store(),
            runtime=_Runtime(
                declared_routes_proven=True,
                bootstrap=lambda: False,
                cleanup_proven=False,
            ),
            record_source=record_source,
        )

    assert raised.value.failure_kind is ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN
    assert raised.value.operator_diagnostic_kind is None


def test_bootstrap_cleanup_failure_remains_the_authoritative_cleanup_gate() -> None:
    record_source = SimpleNamespace(
        record=None,
        failure_kind=ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN,
    )

    with pytest.raises(ProjectOAuthEnrollmentLiveFailed) as raised:
        execute_enrollment_stages(
            provider=AgentProvider.CLAUDE_CODE,
            store=_store(),
            runtime=_Runtime(
                declared_routes_proven=True,
                bootstrap=lambda: False,
                cleanup_proven=True,
            ),
            record_source=record_source,
        )

    assert raised.value.gate == "topology_cleanup_unproven"
    assert raised.value.failure_kind is ProjectOAuthEnrollmentFailureKind.CLEANUP_UNPROVEN
    assert raised.value.stage_records == _expected_stage_records(
        topology=EnrollmentStageStatus.PASSED,
        declared_routes=EnrollmentStageStatus.PASSED,
        official_login_and_stable_snapshot=EnrollmentStageStatus.FAILED,
        reusable_source_record=EnrollmentStageStatus.NOT_REACHED,
        cleanup=EnrollmentStageStatus.FAILED,
    )


def test_missing_record_after_login_never_leaves_ready_reusable() -> None:
    store = _store()
    refresh = b"synthetic-missing-record-refresh-token-0001"

    def persist_without_record() -> bool:
        _enroll_synthetic_claude(store=store, refresh=refresh)
        return True

    with pytest.raises(ProjectOAuthEnrollmentLiveFailed) as raised:
        execute_enrollment_stages(
            provider=AgentProvider.CLAUDE_CODE,
            store=store,
            runtime=_Runtime(
                declared_routes_proven=True,
                bootstrap=persist_without_record,
                cleanup_proven=True,
            ),
            record_source=SimpleNamespace(record=None),
        )

    assert raised.value.gate == "reusable_source_record_unproven"
    assert raised.value.stage_records == _expected_stage_records(
        topology=EnrollmentStageStatus.PASSED,
        declared_routes=EnrollmentStageStatus.PASSED,
        official_login_and_stable_snapshot=EnrollmentStageStatus.PASSED,
        reusable_source_record=EnrollmentStageStatus.FAILED,
        cleanup=EnrollmentStageStatus.PASSED,
    )
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def test_fixed_stage_failure_is_the_only_diagnostic_emitted_by_entrypoint() -> None:
    store = _store()
    output = io.StringIO()
    sensitive_exception_text = "synthetic-secret-must-not-appear"
    records = _expected_stage_records(
        topology=EnrollmentStageStatus.PASSED,
        declared_routes=EnrollmentStageStatus.FAILED,
        official_login_and_stable_snapshot=EnrollmentStageStatus.NOT_REACHED,
        reusable_source_record=EnrollmentStageStatus.NOT_REACHED,
        cleanup=EnrollmentStageStatus.PASSED,
    )

    def fail(*_arguments: object):
        try:
            raise RuntimeError(sensitive_exception_text)
        except RuntimeError:
            raise ProjectOAuthEnrollmentLiveFailed(
                gate="declared_routes_unproven",
                failure_kind=(ProjectOAuthEnrollmentFailureKind.DECLARED_ROUTES_UNPROVEN),
                stage_records=records,
            ) from None

    status = main(
        _arguments(provider=AgentProvider.CLAUDE_CODE),
        stdout=output,
        store_builder=lambda *_arguments: store,
        enrollment_runner=fail,
    )

    assert status == 1
    assert json.loads(output.getvalue()) == {
        "schema_version": RESULT_SCHEMA_VERSION,
        "provider": AgentProvider.CLAUDE_CODE.value,
        "status": "failed",
        "gate": "declared_routes_unproven",
        "failure_kind": "declared_routes_unproven",
        "stages": [
            {"stage": record.stage.value, "status": record.status.value} for record in records
        ],
    }
    assert sensitive_exception_text not in output.getvalue()


def test_operator_diagnostic_uses_one_fixed_stderr_line_without_changing_v2_stdout() -> None:
    store = _store()
    stdout = io.StringIO()
    operator_stderr = io.StringIO()
    records = _expected_stage_records(
        topology=EnrollmentStageStatus.PASSED,
        declared_routes=EnrollmentStageStatus.PASSED,
        official_login_and_stable_snapshot=EnrollmentStageStatus.FAILED,
        reusable_source_record=EnrollmentStageStatus.NOT_REACHED,
        cleanup=EnrollmentStageStatus.PASSED,
    )

    def fail(*_arguments: object):
        raise ProjectOAuthEnrollmentLiveFailed(
            gate="official_login_and_stable_snapshot_failed",
            failure_kind=(ProjectOAuthEnrollmentFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED),
            operator_diagnostic_kind=(OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO),
            stage_records=records,
        )

    status = main(
        _arguments(provider=AgentProvider.CLAUDE_CODE),
        stdout=stdout,
        operator_stderr=operator_stderr,
        store_builder=lambda *_arguments: store,
        enrollment_runner=fail,
    )

    assert status == 1
    assert stdout.getvalue() == (
        '{"failure_kind":"official_login_completion_failed",'
        '"gate":"official_login_and_stable_snapshot_failed",'
        '"provider":"claude_code",'
        f'"schema_version":"{RESULT_SCHEMA_VERSION}",'
        '"stages":['
        '{"stage":"topology","status":"passed"},'
        '{"stage":"declared_routes","status":"passed"},'
        '{"stage":"official_login_and_stable_snapshot","status":"failed"},'
        '{"stage":"reusable_source_record","status":"not_reached"},'
        '{"stage":"cleanup","status":"passed"}],'
        '"status":"failed"}\n'
    )
    assert operator_stderr.getvalue() == "operator_diagnostic=provider_process_nonzero\n"
    combined = stdout.getvalue() + operator_stderr.getvalue()
    for forbidden in (
        "synthetic-exception-text",
        "raw-provider-output",
        "https://secret.invalid",
        "authorization-code-value",
        "oauth-state-value",
        "oauth-token-value",
        "clipboard-value",
    ):
        assert forbidden not in combined


def test_credential_scan_diagnostic_keeps_v2_stdout_and_emits_one_fixed_stderr_line() -> None:
    store = _store()
    stdout = io.StringIO()
    operator_stderr = io.StringIO()
    records = _expected_stage_records(
        topology=EnrollmentStageStatus.PASSED,
        declared_routes=EnrollmentStageStatus.PASSED,
        official_login_and_stable_snapshot=EnrollmentStageStatus.FAILED,
        reusable_source_record=EnrollmentStageStatus.NOT_REACHED,
        cleanup=EnrollmentStageStatus.PASSED,
    )

    def fail(*_arguments: object):
        raise ProjectOAuthEnrollmentLiveFailed(
            gate="official_login_and_stable_snapshot_failed",
            failure_kind=ProjectOAuthEnrollmentFailureKind.CREDENTIAL_SCAN_FAILED,
            operator_diagnostic_kind=(
                OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROVIDER_SEMANTICS_REJECTED
            ),
            stage_records=records,
        )

    status = main(
        _arguments(provider=AgentProvider.CLAUDE_CODE),
        stdout=stdout,
        operator_stderr=operator_stderr,
        store_builder=lambda *_arguments: store,
        enrollment_runner=fail,
    )

    assert status == 1
    assert stdout.getvalue() == (
        '{"failure_kind":"credential_scan_failed",'
        '"gate":"official_login_and_stable_snapshot_failed",'
        '"provider":"claude_code",'
        f'"schema_version":"{RESULT_SCHEMA_VERSION}",'
        '"stages":['
        '{"stage":"topology","status":"passed"},'
        '{"stage":"declared_routes","status":"passed"},'
        '{"stage":"official_login_and_stable_snapshot","status":"failed"},'
        '{"stage":"reusable_source_record","status":"not_reached"},'
        '{"stage":"cleanup","status":"passed"}],'
        '"status":"failed"}\n'
    )
    assert operator_stderr.getvalue() == (
        "operator_diagnostic=credential_scanner_provider_semantics_rejected\n"
    )


def test_success_and_blocked_results_emit_no_operator_diagnostic() -> None:
    blocked_stdout = io.StringIO()
    blocked_stderr = io.StringIO()
    blocked = main(
        _arguments(provider=AgentProvider.CLAUDE_CODE, acknowledge=False),
        stdout=blocked_stdout,
        operator_stderr=blocked_stderr,
        store_builder=lambda *_arguments: (_ for _ in ()).throw(
            AssertionError("blocked enrollment must not build a store")
        ),
    )
    ready_store = _store()
    ready_store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-ready-refresh-token-0002"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    ready_stdout = io.StringIO()
    ready_stderr = io.StringIO()
    ready = main(
        _arguments(provider=AgentProvider.CLAUDE_CODE),
        stdout=ready_stdout,
        operator_stderr=ready_stderr,
        store_builder=lambda *_arguments: ready_store,
    )

    assert blocked == 2
    assert ready == 0
    assert blocked_stderr.getvalue() == ""
    assert ready_stderr.getvalue() == ""


def test_failure_gate_must_name_the_stage_that_failed() -> None:
    records = _expected_stage_records(
        topology=EnrollmentStageStatus.PASSED,
        declared_routes=EnrollmentStageStatus.FAILED,
        official_login_and_stable_snapshot=EnrollmentStageStatus.NOT_REACHED,
        reusable_source_record=EnrollmentStageStatus.NOT_REACHED,
        cleanup=EnrollmentStageStatus.PASSED,
    )

    with pytest.raises(
        ValueError,
        match=r"\Aproject OAuth enrollment failure gate contradicts stages\Z",
    ):
        ProjectOAuthEnrollmentLiveFailed(
            gate="official_login_and_stable_snapshot_failed",
            stage_records=records,
        )


def test_uncertain_item_fails_closed_without_replacement_or_ui() -> None:
    store = _store()
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-uncertain-refresh-token-0001"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    store.acquire(AgentProvider.CLAUDE_CODE).abandon()
    output = io.StringIO()

    status = main(
        _arguments(provider=AgentProvider.CLAUDE_CODE),
        stdout=output,
        store_builder=lambda *_arguments: store,
        enrollment_runner=lambda *_arguments: (_ for _ in ()).throw(
            AssertionError("UNCERTAIN must not be silently replaced")
        ),
    )

    assert status == 2
    assert json.loads(output.getvalue())["gate"] == "credential_state_uncertain"


def test_uncertain_item_requires_exact_repair_acknowledgement_then_reuses_ready() -> None:
    store = _store()
    stale = b"synthetic-stale-uncertain-refresh-token-0001"
    fresh = b"synthetic-fresh-repair-refresh-token-0001"
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(stale),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    store.acquire(AgentProvider.CLAUDE_CODE).abandon()
    output = io.StringIO()
    enrollment_calls: list[bool] = []

    def repair(provider: AgentProvider, selected_store: ProjectOAuthKeychainStore):
        enrollment_calls.append(True)
        return _passed_live_result(
            _executor(
                provider=provider,
                store=selected_store,
                official_transport=_OfficialTransport((fresh,)),
                enrollment_export_transport=_EnrollmentExportTransport(
                    values=(fresh,),
                    payload=fresh,
                ),
            ).enroll(
                target=_target(provider),
                destroy_credential_container=lambda _timeout: True,
                work_timeout_seconds=60.0,
                cleanup_timeout_seconds=15.0,
            )
        )

    status = main(
        _arguments(
            provider=AgentProvider.CLAUDE_CODE,
            repair=True,
        ),
        stdout=output,
        store_builder=lambda *_arguments: store,
        enrollment_runner=repair,
    )

    assert status == 0
    assert json.loads(output.getvalue())["status"] == "repaired"
    assert enrollment_calls == [True]
    assert store.require_ready(AgentProvider.CLAUDE_CODE).ready is True


def _arguments(
    *,
    provider: AgentProvider,
    acknowledge: bool = True,
    repair: bool = False,
) -> list[str]:
    result = [
        "--provider",
        provider.value,
        "--helper-executable",
        str(_HELPER_PATH),
        "--helper-content-sha256",
        "a" * 64,
        "--lock-root",
        str(_LOCK_ROOT),
    ]
    if acknowledge:
        result.insert(0, ACKNOWLEDGEMENT)
    if repair:
        result.insert(0, REPAIR_ACKNOWLEDGEMENT)
    return result


def _store() -> ProjectOAuthKeychainStore:
    return ProjectOAuthKeychainStore(backend=_Backend())


class _Runtime:
    def __init__(
        self,
        *,
        declared_routes_proven: bool,
        bootstrap,
        cleanup_proven: bool,
    ) -> None:
        self._declared_routes_proven = declared_routes_proven
        self._bootstrap = bootstrap
        self._cleanup_proven = cleanup_proven

    def open(self, **_arguments: object) -> object:
        return object()

    def prove_declared_routes(self) -> bool:
        return self._declared_routes_proven

    def bootstrap_official_user_assisted(self) -> bool:
        return self._bootstrap()

    def close_resources(self) -> bool:
        return self._cleanup_proven


def _enroll_synthetic_claude(
    *,
    store: ProjectOAuthKeychainStore,
    refresh: bytes,
):
    return _executor(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        official_transport=_OfficialTransport((refresh,)),
        enrollment_export_transport=_EnrollmentExportTransport(
            values=(refresh,),
            payload=refresh,
        ),
    ).enroll(
        target=_target(AgentProvider.CLAUDE_CODE),
        destroy_credential_container=lambda _timeout: True,
        work_timeout_seconds=60.0,
        cleanup_timeout_seconds=15.0,
    )


def _expected_stage_records(
    *,
    topology: EnrollmentStageStatus,
    declared_routes: EnrollmentStageStatus,
    official_login_and_stable_snapshot: EnrollmentStageStatus,
    reusable_source_record: EnrollmentStageStatus,
    cleanup: EnrollmentStageStatus,
) -> tuple[ProjectOAuthEnrollmentStageRecord, ...]:
    return (
        ProjectOAuthEnrollmentStageRecord(EnrollmentStage.TOPOLOGY, topology),
        ProjectOAuthEnrollmentStageRecord(
            EnrollmentStage.DECLARED_ROUTES,
            declared_routes,
        ),
        ProjectOAuthEnrollmentStageRecord(
            EnrollmentStage.OFFICIAL_LOGIN_AND_STABLE_SNAPSHOT,
            official_login_and_stable_snapshot,
        ),
        ProjectOAuthEnrollmentStageRecord(
            EnrollmentStage.REUSABLE_SOURCE_RECORD,
            reusable_source_record,
        ),
        ProjectOAuthEnrollmentStageRecord(EnrollmentStage.CLEANUP, cleanup),
    )


def _passed_live_result(enrollment) -> ProjectOAuthEnrollmentLiveResult:
    return ProjectOAuthEnrollmentLiveResult(
        enrollment=enrollment,
        stage_records=_expected_stage_records(
            topology=EnrollmentStageStatus.PASSED,
            declared_routes=EnrollmentStageStatus.PASSED,
            official_login_and_stable_snapshot=EnrollmentStageStatus.PASSED,
            reusable_source_record=EnrollmentStageStatus.PASSED,
            cleanup=EnrollmentStageStatus.PASSED,
        ),
    )
