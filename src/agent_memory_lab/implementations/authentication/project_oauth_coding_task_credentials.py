"""Fail-closed reusable OAuth ownership for one CodingTask."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from enum import Enum

from agent_memory_lab.authentication import (
    AgentProvider,
    ContainerCredentialStoreTarget,
    CredentialBootstrapEvidence,
    CredentialBootstrapMethod,
    CredentialMaterializationPlan,
    CredentialMaterializationResult,
    CredentialMaterializerUnavailable,
    CredentialSecretGeneration,
    CredentialSecretRegistrar,
    CredentialSecretRegistrationEvidence,
    credential_registration_context_sha256,
)
from agent_memory_lab.authentication.official_oauth import (
    BoundedCredentialSecretRead,
    CredentialRotationObservationPoint,
    CredentialRotationRegistrationRecord,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainLease,
    ProjectOAuthKeychainState,
    ProjectOAuthReleaseReceipt,
    ProjectOAuthRotationCommitReceipt,
)
from agent_memory_lab.implementations.authentication.project_oauth_initial_materialization import (
    ProjectOAuthInitialMaterializationPhase,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    OfficialOAuthOperatorDiagnosticKind,
    ReusableOAuthRotationExport,
    SubprocessDockerReusableOAuthTransport,
)
from agent_memory_lab.models.memory import validate_stable_identifier


class ProjectOAuthCodingTaskCredentialState(str, Enum):
    """Controller states visible to production lifecycle integration."""

    ACQUIRED = "ACQUIRED"
    ACTIVE = "ACTIVE"
    READY = "READY"
    UNCERTAIN = "UNCERTAIN"


class ProjectOAuthCodingTaskCredentialControllerFailed(RuntimeError):
    """A fixed, secret-free lifecycle failure."""

    def __init__(self, reason: str) -> None:
        if reason not in {
            "credential_state_uncertain",
            "operation_not_admitted",
        }:
            raise ValueError("reason is not a CodingTask credential controller failure")
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class ProjectOAuthInitialCredentialMaterialization:
    """Initial tmpfs materialization plus its mandatory immediate writeback."""

    materialization_result: CredentialMaterializationResult
    initial_secret_registration: CredentialSecretRegistrationEvidence
    initial_writeback_secret_registration: CredentialSecretRegistrationEvidence
    initial_writeback_commit: ProjectOAuthRotationCommitReceipt

    def __post_init__(self) -> None:
        if type(self.materialization_result) is not CredentialMaterializationResult:
            raise TypeError("materialization_result must be a CredentialMaterializationResult")
        plan = self.materialization_result.plan
        if (
            type(self.initial_secret_registration) is not CredentialSecretRegistrationEvidence
            or self.initial_secret_registration.generation
            is not CredentialSecretGeneration.INITIAL_BOOTSTRAP
            or self.initial_secret_registration.generation_id
            != f"bootstrap-{plan.gateway_identity.identity_id}"
        ):
            raise ValueError("initial secret registration differs from the CodingTask plan")
        context = credential_registration_context_sha256(plan)
        if self.initial_secret_registration.registration_context_sha256 != context:
            raise ValueError("initial secret registration differs from the CodingTask plan")
        if (
            type(self.initial_writeback_secret_registration)
            is not CredentialSecretRegistrationEvidence
            or self.initial_writeback_secret_registration.generation
            is not CredentialSecretGeneration.OAUTH_ROTATION
            or self.initial_writeback_secret_registration.generation_id
            != f"{plan.coding_task_id}:initial-oauth-rotation"
            or self.initial_writeback_secret_registration.registration_context_sha256 != context
        ):
            raise ValueError("initial writeback registration differs from the CodingTask plan")
        if (
            type(self.initial_writeback_commit) is not ProjectOAuthRotationCommitReceipt
            or self.initial_writeback_commit.provider is not plan.provider
            or self.initial_writeback_commit.state is not ProjectOAuthKeychainState.IN_USE
            or self.initial_writeback_commit.rotation_writeback_completed is not True
        ):
            raise ValueError("initial writeback commit differs from the CodingTask plan")


@dataclass(frozen=True)
class ProjectOAuthAttemptCredentialRotation:
    """One stopped Attempt's registered and durably persisted OAuth generation."""

    registration_record: CredentialRotationRegistrationRecord
    writeback_commit: ProjectOAuthRotationCommitReceipt

    def __post_init__(self) -> None:
        if type(self.registration_record) is not CredentialRotationRegistrationRecord:
            raise TypeError("registration_record must be a CredentialRotationRegistrationRecord")
        if (
            type(self.writeback_commit) is not ProjectOAuthRotationCommitReceipt
            or self.writeback_commit.state is not ProjectOAuthKeychainState.IN_USE
            or self.writeback_commit.rotation_writeback_completed is not True
        ):
            raise ValueError("writeback_commit must prove an in-use project OAuth rotation")


class ProjectOAuthCodingTaskCredentialController:
    """Own one project credential lease from tmpfs materialization through destruction.

    The interface deliberately exposes only the three lifecycle transitions that the
    production runtime must order: initial materialization, stopped-Attempt writeback,
    and final release after the credential-bearing container is destroyed.
    """

    def __init__(
        self,
        *,
        lease: ProjectOAuthKeychainLease,
        plan: CredentialMaterializationPlan,
        transport: SubprocessDockerReusableOAuthTransport,
        secret_registrar: CredentialSecretRegistrar,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(lease) is not ProjectOAuthKeychainLease:
            raise TypeError("lease must be a ProjectOAuthKeychainLease")
        try:
            if type(plan) is not CredentialMaterializationPlan:
                raise TypeError("plan must be a CredentialMaterializationPlan")
            if type(transport) is not SubprocessDockerReusableOAuthTransport:
                raise TypeError("transport must be a SubprocessDockerReusableOAuthTransport")
            if type(secret_registrar) is not CredentialSecretRegistrar:
                raise TypeError("secret_registrar must be a CredentialSecretRegistrar")
            if not callable(monotonic_clock):
                raise TypeError("monotonic_clock must be callable")
            if (
                lease.provider is not plan.provider
                or lease.state is not ProjectOAuthKeychainState.IN_USE
                or plan.bootstrap_method
                is not CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE
            ):
                raise ValueError("project OAuth lease differs from the CodingTask plan")
            expected_profile = build_project_oauth_materialization_profile(plan.provider)
            if (
                plan.profile_contract_id != expected_profile.profile_contract_id
                or plan.profile_content_sha256 != expected_profile.profile_content_sha256
                or plan.requested_scopes != expected_profile.requested_scopes
                or plan.bootstrap_method is not expected_profile.bootstrap_method
                or plan.container_credential_root != expected_profile.container_credential_root
                or plan.ambient_provider_credential_source_read
                is not expected_profile.ambient_provider_credential_source_read
                or plan.project_credential_source_read
                is not expected_profile.project_credential_source_read
                or plan.host_credential_source_mounted
                is not expected_profile.host_credential_source_mounted
                or plan.project_credential_source_persisted
                is not expected_profile.project_credential_source_persisted
                or plan.raw_credential_values_persisted_in_run_artifacts
                is not expected_profile.raw_credential_values_persisted_in_run_artifacts
            ):
                raise ValueError("CodingTask plan differs from the exact project OAuth profile")
        except BaseException:
            _abandon_without_masking(lease)
            raise
        self._lease = lease
        self._acquired_ready_generation = lease.generation
        self._plan = plan
        self._transport = transport
        self._secret_registrar = secret_registrar
        self._monotonic_clock = monotonic_clock
        self._state = ProjectOAuthCodingTaskCredentialState.ACQUIRED
        self._initial_materialization: ProjectOAuthInitialCredentialMaterialization | None = None
        self._initial_materialization_phase: (ProjectOAuthInitialMaterializationPhase | None) = None
        self._attempt_rotation_records: dict[str, ProjectOAuthAttemptCredentialRotation] = {}
        self._attempt_rotation_targets: dict[str, ContainerCredentialStoreTarget] = {}
        self._release_receipt: ProjectOAuthReleaseReceipt | None = None

    @property
    def state(self) -> ProjectOAuthCodingTaskCredentialState:
        return self._state

    @property
    def acquired_ready_generation(self) -> int:
        """Return the READY generation acquired by this controller's lease."""

        return self._acquired_ready_generation

    @property
    def persisted_generation(self) -> int:
        return self._lease.generation

    @property
    def initial_materialization_phase(
        self,
    ) -> ProjectOAuthInitialMaterializationPhase | None:
        """Return only the last entered fixed phase; never an exception or value."""

        return self._initial_materialization_phase

    def materialize_and_persist_initial_generation(
        self,
        *,
        timeout_seconds: float | None = None,
        absolute_work_deadline_monotonic: float | None = None,
    ) -> ProjectOAuthInitialCredentialMaterialization:
        """Consume the source once, materialize tmpfs, then immediately write it back."""

        if self._state is ProjectOAuthCodingTaskCredentialState.UNCERTAIN:
            raise ProjectOAuthCodingTaskCredentialControllerFailed("credential_state_uncertain")
        if self._initial_materialization is not None:
            return self._initial_materialization
        if self._state is not ProjectOAuthCodingTaskCredentialState.ACQUIRED:
            raise ProjectOAuthCodingTaskCredentialControllerFailed("operation_not_admitted")

        source_payload: bytearray | None = None
        initial_read: BoundedCredentialSecretRead | None = None
        deadline: float | None = None
        self._initial_materialization_phase = ProjectOAuthInitialMaterializationPhase.STORE_PREPARE
        try:
            deadline = self._resolve_initial_deadline(
                timeout_seconds=timeout_seconds,
                absolute_work_deadline_monotonic=absolute_work_deadline_monotonic,
            )
            source_payload = self._lease.take_materialization_payload()
            self._initial_materialization_phase = (
                ProjectOAuthInitialMaterializationPhase.PROVIDER_REFRESH_PROCESS
            )
            if self._plan.provider is AgentProvider.CLAUDE_CODE:
                self._remaining(deadline)
                initial_read = self._transport.materialize_claude_refresh_token(
                    plan=self._plan,
                    refresh_token=source_payload,
                    granted_scopes=self._lease.claude_granted_scopes,
                    absolute_work_deadline_monotonic=deadline,
                )
            else:
                self._remaining(deadline)
                initial_read = self._transport.materialize_codex_auth_json(
                    plan=self._plan,
                    auth_json=source_payload,
                    absolute_work_deadline_monotonic=deadline,
                )
            source_payload = None
            self._initial_materialization_phase = (
                ProjectOAuthInitialMaterializationPhase.CREDENTIAL_SCAN
            )
            if type(initial_read) is not BoundedCredentialSecretRead:
                raise CredentialMaterializerUnavailable(
                    "reusable OAuth transport returned invalid initial evidence"
                )
            initial_registration = self._secret_registrar.register(
                owner=initial_read.owner,
                generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
                generation_id=f"bootstrap-{self._plan.gateway_identity.identity_id}",
            )
            bootstrap_evidence = CredentialBootstrapEvidence.registered(
                plan=self._plan,
                secret_registration=initial_registration,
                credential_materialized_in_isolated_store=(initial_read.credential_file_validated),
                ambient_provider_credential_source_read=False,
                project_credential_source_read=True,
                host_credential_source_mounted=False,
                project_credential_source_persisted=True,
                raw_credential_values_persisted_in_run_artifacts=False,
                raw_process_output_persisted=(initial_read.raw_process_output_persisted),
                bounded_secret_buffers_cleared=(
                    initial_read.provider_output_buffers_cleared and initial_read.owner.destroyed
                ),
            )
            materialization_result = CredentialMaterializationResult.registered(
                plan=self._plan,
                bootstrap_evidence=bootstrap_evidence,
            )
            writeback_registration, writeback_commit = self._register_and_commit_current_generation(
                generation_id=(f"{self._plan.coding_task_id}:initial-oauth-rotation"),
                absolute_work_deadline_monotonic=deadline,
                initial_materialization=True,
            )
            self._remaining(deadline)
            completed = ProjectOAuthInitialCredentialMaterialization(
                materialization_result=materialization_result,
                initial_secret_registration=initial_registration,
                initial_writeback_secret_registration=writeback_registration,
                initial_writeback_commit=writeback_commit,
            )
            self._remaining(deadline)
            self._initial_materialization = completed
            self._state = ProjectOAuthCodingTaskCredentialState.ACTIVE
            return completed
        except BaseException as error:
            if isinstance(error, OfficialOAuthDockerTransportFailed):
                self._initial_materialization_phase = _initial_phase_for_transport_failure(error)
            self._mark_uncertain(absolute_deadline_monotonic=deadline)
            raise
        finally:
            if source_payload is not None:
                _clear(source_payload)
            if initial_read is not None:
                initial_read.owner.destroy()

    def register_and_persist_attempt_rotation(
        self,
        *,
        attempt_id: str,
        observation_point: CredentialRotationObservationPoint,
        timeout_seconds: float,
        active_target: ContainerCredentialStoreTarget | None = None,
    ) -> ProjectOAuthAttemptCredentialRotation:
        """Persist one stopped Attempt's current credential before phase seal."""

        validate_stable_identifier("attempt_id", attempt_id)
        if type(observation_point) is not CredentialRotationObservationPoint:
            raise TypeError("observation_point must be a CredentialRotationObservationPoint")
        if (
            observation_point.agent_processes_stopped is not True
            or observation_point.agent_phase_seal_started is not False
        ):
            raise ValueError(
                "credential rotation must be observed after Agent stop and before seal"
            )
        _require_timeout_seconds(timeout_seconds)
        selected_target = self._plan.target if active_target is None else active_target
        if type(selected_target) is not ContainerCredentialStoreTarget:
            raise TypeError("active_target must be a ContainerCredentialStoreTarget")
        if (
            selected_target.gateway_identity != self._plan.gateway_identity
            or selected_target.container_credential_root
            != self._plan.container_credential_root
        ):
            raise ValueError("active OAuth target differs from the CodingTask plan")
        if self._state is ProjectOAuthCodingTaskCredentialState.UNCERTAIN:
            raise ProjectOAuthCodingTaskCredentialControllerFailed("credential_state_uncertain")
        prior = self._attempt_rotation_records.get(attempt_id)
        if prior is not None:
            if self._attempt_rotation_targets[attempt_id] != selected_target:
                raise ValueError("attempt rotation target cannot change")
            return prior
        if self._state is not ProjectOAuthCodingTaskCredentialState.ACTIVE:
            raise ProjectOAuthCodingTaskCredentialControllerFailed("operation_not_admitted")
        deadline: float | None = None
        try:
            deadline = self._deadline(timeout_seconds)
            registration, commit = self._register_and_commit_current_generation(
                generation_id=f"{attempt_id}:oauth-rotation",
                absolute_work_deadline_monotonic=deadline,
                active_target=selected_target,
            )
            record = ProjectOAuthAttemptCredentialRotation(
                registration_record=CredentialRotationRegistrationRecord(
                    coding_task_id=self._plan.coding_task_id,
                    gateway_identity_id=self._plan.gateway_identity.identity_id,
                    secret_registration=registration,
                    after_agent_process_stop=True,
                    before_agent_phase_seal=True,
                    raw_process_output_persisted=False,
                    bounded_secret_buffers_cleared=True,
                ),
                writeback_commit=commit,
            )
            self._attempt_rotation_records[attempt_id] = record
            self._attempt_rotation_targets[attempt_id] = selected_target
            return record
        except BaseException:
            self._mark_uncertain(absolute_deadline_monotonic=deadline)
            raise

    def release_after_materialization_destroyed(
        self,
        *,
        destruction_proven: bool,
    ) -> ProjectOAuthReleaseReceipt:
        """Release READY only after the credential-bearing container is gone."""

        if type(destruction_proven) is not bool:
            raise TypeError("destruction_proven must be a boolean")
        if self._state is ProjectOAuthCodingTaskCredentialState.UNCERTAIN:
            raise ProjectOAuthCodingTaskCredentialControllerFailed("credential_state_uncertain")
        if self._release_receipt is not None:
            return self._release_receipt
        if self._state is not ProjectOAuthCodingTaskCredentialState.ACTIVE:
            self._mark_uncertain()
            raise ProjectOAuthCodingTaskCredentialControllerFailed("operation_not_admitted")
        try:
            receipt = self._lease.release_after_materialization_destroyed(
                destruction_proven=destruction_proven,
            )
            if (
                type(receipt) is not ProjectOAuthReleaseReceipt
                or receipt.provider is not self._plan.provider
                or receipt.state is not ProjectOAuthKeychainState.READY
                or receipt.generation != self._lease.generation
                or receipt.rotation_writeback_completed is not True
                or receipt.materialization_destruction_proven is not True
            ):
                raise ProjectOAuthCodingTaskCredentialControllerFailed("operation_not_admitted")
            self._release_receipt = receipt
            self._state = ProjectOAuthCodingTaskCredentialState.READY
            return receipt
        except BaseException:
            self._mark_uncertain()
            raise

    def abandon(self) -> None:
        """Idempotently terminate an unreleased CodingTask as UNCERTAIN."""

        if self._state in {
            ProjectOAuthCodingTaskCredentialState.READY,
            ProjectOAuthCodingTaskCredentialState.UNCERTAIN,
        }:
            return
        try:
            self._lease.abandon()
        finally:
            self._state = ProjectOAuthCodingTaskCredentialState.UNCERTAIN

    def _register_and_commit_current_generation(
        self,
        *,
        generation_id: str,
        timeout_seconds: float | None = None,
        absolute_work_deadline_monotonic: float | None = None,
        initial_materialization: bool = False,
        active_target: ContainerCredentialStoreTarget | None = None,
    ) -> tuple[CredentialSecretRegistrationEvidence, ProjectOAuthRotationCommitReceipt,]:
        exported: ReusableOAuthRotationExport | None = None
        transferred_payload: bytearray | None = None
        export_plan = (
            self._plan
            if active_target is None
            else replace(self._plan, target=active_target)
        )
        try:
            if type(initial_materialization) is not bool:
                raise TypeError("initial_materialization must be a boolean")
            if initial_materialization:
                self._initial_materialization_phase = (
                    ProjectOAuthInitialMaterializationPhase.ROTATION_EXPORT
                )
            if (timeout_seconds is None) is (absolute_work_deadline_monotonic is None):
                raise ValueError("provide exactly one rotation timeout or absolute work deadline")
            if absolute_work_deadline_monotonic is None:
                exported = self._transport.export_rotation_payload(
                    plan=export_plan,
                    timeout_seconds=timeout_seconds,
                )
            else:
                self._remaining(absolute_work_deadline_monotonic)
                exported = self._transport.export_rotation_payload(
                    plan=export_plan,
                    absolute_work_deadline_monotonic=(absolute_work_deadline_monotonic),
                )
            if type(exported) is not ReusableOAuthRotationExport:
                raise CredentialMaterializerUnavailable(
                    "reusable OAuth transport returned invalid rotation evidence"
                )
            registration = self._secret_registrar.register(
                owner=exported.credential_secret_read.owner,
                generation=CredentialSecretGeneration.OAUTH_ROTATION,
                generation_id=generation_id,
            )
            if initial_materialization:
                self._initial_materialization_phase = (
                    ProjectOAuthInitialMaterializationPhase.KEYCHAIN_WRITEBACK
                )
            expected_generation = self._lease.generation + 1
            transferred_payload = exported.rotation_payload_owner.take()
            if absolute_work_deadline_monotonic is not None:
                self._remaining(absolute_work_deadline_monotonic)
            commit = self._lease.commit_rotation(
                transferred_payload,
                claude_granted_scopes=exported.claude_granted_scopes,
                absolute_deadline_monotonic=absolute_work_deadline_monotonic,
            )
            if initial_materialization:
                self._initial_materialization_phase = (
                    ProjectOAuthInitialMaterializationPhase.DEADLINE_COMMIT
                )
            if absolute_work_deadline_monotonic is not None:
                self._remaining(absolute_work_deadline_monotonic)
            if (
                type(commit) is not ProjectOAuthRotationCommitReceipt
                or commit.provider is not self._plan.provider
                or commit.state is not ProjectOAuthKeychainState.IN_USE
                or commit.generation != expected_generation
                or commit.rotation_writeback_completed is not True
            ):
                raise ProjectOAuthCodingTaskCredentialControllerFailed("operation_not_admitted")
            return registration, commit
        finally:
            if transferred_payload is not None:
                _clear(transferred_payload)
            if exported is not None:
                exported.credential_secret_read.owner.destroy()
                exported.rotation_payload_owner.destroy()

    def _deadline(self, timeout_seconds: float) -> float:
        started = self._monotonic_clock()
        if (
            isinstance(started, bool)
            or not isinstance(started, (int, float))
            or not math.isfinite(started)
            or started < 0
        ):
            raise ValueError("monotonic clock returned an invalid value")
        deadline = float(started) + float(timeout_seconds)
        if not math.isfinite(deadline):
            raise ValueError("credential operation deadline is invalid")
        return deadline

    def _resolve_initial_deadline(
        self,
        *,
        timeout_seconds: float | None,
        absolute_work_deadline_monotonic: float | None,
    ) -> float:
        if (timeout_seconds is None) is (absolute_work_deadline_monotonic is None):
            raise ValueError(
                "provide exactly one of timeout_seconds or " "absolute_work_deadline_monotonic"
            )
        if timeout_seconds is not None:
            _require_timeout_seconds(timeout_seconds)
            return self._deadline(timeout_seconds)
        assert absolute_work_deadline_monotonic is not None
        if (
            isinstance(absolute_work_deadline_monotonic, bool)
            or not isinstance(absolute_work_deadline_monotonic, (int, float))
            or not math.isfinite(absolute_work_deadline_monotonic)
            or absolute_work_deadline_monotonic <= 0
        ):
            raise ValueError("absolute_work_deadline_monotonic must be positive and finite")
        deadline = float(absolute_work_deadline_monotonic)
        self._remaining(deadline)
        return deadline

    def _remaining(self, deadline: float) -> float:
        now = self._monotonic_clock()
        if (
            isinstance(now, bool)
            or not isinstance(now, (int, float))
            or not math.isfinite(now)
            or now < 0
        ):
            raise CredentialMaterializerUnavailable("reusable OAuth operation clock failed")
        remaining = deadline - float(now)
        if not math.isfinite(remaining) or remaining <= 0:
            raise CredentialMaterializerUnavailable("reusable OAuth operation deadline exceeded")
        return remaining

    def _mark_uncertain(
        self,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> None:
        with suppress(BaseException):
            self._lease.abandon(
                absolute_deadline_monotonic=absolute_deadline_monotonic,
            )
        self._state = ProjectOAuthCodingTaskCredentialState.UNCERTAIN


def _abandon_without_masking(lease: ProjectOAuthKeychainLease) -> None:
    with suppress(BaseException):
        lease.abandon()


def _initial_phase_for_transport_failure(
    error: OfficialOAuthDockerTransportFailed,
) -> ProjectOAuthInitialMaterializationPhase:
    if type(error) is not OfficialOAuthDockerTransportFailed:
        raise TypeError("error must be an OfficialOAuthDockerTransportFailed")
    if error.kind is OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED:
        return ProjectOAuthInitialMaterializationPhase.STORE_PREPARE
    if error.kind is OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED:
        return ProjectOAuthInitialMaterializationPhase.CREDENTIAL_SCAN
    if error.kind is OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED:
        return ProjectOAuthInitialMaterializationPhase.ROTATION_EXPORT
    if (
        error.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
        and error.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
    ):
        return ProjectOAuthInitialMaterializationPhase.PROVIDER_PROCESS_QUIESCENCE
    return ProjectOAuthInitialMaterializationPhase.PROVIDER_REFRESH_PROCESS


def _require_timeout_seconds(timeout_seconds: float) -> None:
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be positive and finite")


def _clear(value: bytearray) -> None:
    value[:] = b"\x00" * len(value)
    value.clear()
