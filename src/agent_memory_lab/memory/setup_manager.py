"""Transactional materialization and cleanup of declared memory contributions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import NoReturn, Protocol

from agent_memory_lab.execution.host_deadline import HostDeadlineExpired
from agent_memory_lab.memory.setup_journal import (
    AppliedMemorySetupJournal,
    MemorySetupJournalError,
)
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    ContributionRemovalRequest,
    MemoryCleanupAttribution,
    MemoryCleanupErrnoClass,
    MemoryCleanupFailureKind,
    MemoryCleanupFailureObservation,
    MemoryCleanupFailureOperation,
    MemoryCleanupFailurePoint,
    MemoryCleanupOperationError,
    MemoryCleanupRecord,
    MemoryCleanupResourceKind,
    MemoryCleanupStatus,
    MemoryContribution,
    MemoryIntegrationPoint,
    MemorySetupPlan,
    MemorySetupStatus,
    PreparedContributionRecordEntry,
    validate_optional_sha256,
)


class MemorySetupManagerError(RuntimeError):
    """The setup transaction contract or its deterministic registry is invalid."""


class MemoryContributionSetupError(RuntimeError):
    """A contribution cannot be installed for a mechanism-owned, scored reason."""


class MemoryContributionRemovalError(RuntimeError):
    """A typed cleanup refusal with evidence-based attribution."""

    def __init__(self, reason: str, *, attribution: MemoryCleanupAttribution) -> None:
        if not isinstance(reason, str) or not reason:
            raise ValueError("removal failure reason must be a non-empty string")
        if not isinstance(attribution, MemoryCleanupAttribution):
            raise ValueError("removal failure attribution must be a MemoryCleanupAttribution")
        super().__init__(reason)
        self.attribution = attribution


class MemorySetupMaterializationFailed(MemorySetupManagerError):
    """A failed materialization carrying the exact record available for rollback."""

    def __init__(
        self,
        reason: str,
        *,
        failed_contribution_id: str,
        setup_record: AppliedMemorySetupRecord,
    ) -> None:
        super().__init__(reason)
        self.failed_contribution_id = failed_contribution_id
        self.setup_record = setup_record


class MemorySetupTransactionFailed(MemorySetupMaterializationFailed):
    """A mechanism-owned failure or timeout with sealed partial setup evidence."""


class MemorySetupHarnessFailed(MemorySetupMaterializationFailed):
    """A journal, registry, adapter, or control-plane failure with rollback evidence."""


@dataclass(frozen=True)
class AppliedContributionResult:
    """The durable evidence appended only after one contribution apply succeeds."""

    contribution_id: str
    applied_content_sha256: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.contribution_id, str) or not self.contribution_id:
            raise ValueError("contribution_id must be a non-empty string")
        validate_optional_sha256("applied_content_sha256", self.applied_content_sha256)


@dataclass(frozen=True)
class RemovedContribution:
    """Positive evidence that a serialized cleanup descriptor was reconciled."""

    contribution_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.contribution_id, str) or not self.contribution_id:
            raise ValueError("contribution_id must be a non-empty string")


class ContributionApplyContext(Protocol):
    """Minimum identity shared by harness-owned, applier-specific apply contexts."""

    benchmark_run_id: str
    coding_task_id: str


class ContributionRemovalContext(Protocol):
    """Minimum identity shared by narrower, applier-specific removal contexts."""

    benchmark_run_id: str
    coding_task_id: str


@dataclass(frozen=True)
class CleanupBoundaryVerified:
    """Positive typed evidence that context-wide cleanup invariants hold."""


class CleanupBoundaryVerifier(ABC):
    """Verify context-wide invariants after all contribution removals finish."""

    @abstractmethod
    def verify(
        self,
        context: ContributionRemovalContext,
    ) -> CleanupBoundaryVerified:
        """Return typed positive evidence or raise a typed removal failure."""


class MemoryContributionApplier(ABC):
    """Prepare, apply, and remove exactly one frozen contribution type."""

    contribution_type: type[MemoryContribution]
    integration_point: MemoryIntegrationPoint
    cleanup_resource_kind: MemoryCleanupResourceKind

    @abstractmethod
    def prepare(
        self,
        contribution: MemoryContribution,
        context: ContributionApplyContext,
    ) -> PreparedContributionRecordEntry:
        """Return frozen cleanup evidence without performing an external side effect."""

    @abstractmethod
    def apply(
        self,
        prepared: PreparedContributionRecordEntry,
        context: ContributionApplyContext,
    ) -> AppliedContributionResult:
        """Apply only after the manager has fsynced the prepared record."""

    @abstractmethod
    def remove(
        self,
        request: ContributionRemovalRequest,
        context: ContributionRemovalContext,
    ) -> RemovedContribution:
        """Remove the task binding/surface described by durable cleanup evidence."""


CleanupDescriptorKey = tuple[MemoryIntegrationPoint, MemoryCleanupResourceKind]


class _CleanupFailureSource(str, Enum):
    CONTRIBUTION = "contribution"
    BOUNDARY = "boundary"


@dataclass(frozen=True)
class _CleanupFailure:
    source: _CleanupFailureSource
    reason: str
    attribution: MemoryCleanupAttribution
    point: MemoryCleanupFailurePoint
    kind: MemoryCleanupFailureKind
    contribution_id: str | None = None
    operation: MemoryCleanupFailureOperation | None = None
    errno_class: MemoryCleanupErrnoClass | None = None

    def __post_init__(self) -> None:
        if self.source is _CleanupFailureSource.CONTRIBUTION:
            if not isinstance(self.contribution_id, str) or not self.contribution_id:
                raise MemorySetupManagerError(
                    "contribution cleanup failure requires a contribution id"
                )
        elif self.contribution_id is not None:
            raise MemorySetupManagerError("cleanup boundary failure cannot carry a contribution id")
        if (self.operation is None) != (self.errno_class is None):
            raise MemorySetupManagerError(
                "cleanup operation and errno class must both be present or absent"
            )

    @classmethod
    def for_contribution(
        cls,
        contribution_id: str,
        *,
        reason: str,
        attribution: MemoryCleanupAttribution,
        point: MemoryCleanupFailurePoint,
        kind: MemoryCleanupFailureKind,
        operation: MemoryCleanupFailureOperation | None = None,
        errno_class: MemoryCleanupErrnoClass | None = None,
    ) -> _CleanupFailure:
        return cls(
            source=_CleanupFailureSource.CONTRIBUTION,
            contribution_id=contribution_id,
            reason=reason,
            attribution=attribution,
            point=point,
            kind=kind,
            operation=operation,
            errno_class=errno_class,
        )

    @classmethod
    def for_boundary(
        cls,
        *,
        reason: str,
        attribution: MemoryCleanupAttribution,
        kind: MemoryCleanupFailureKind,
    ) -> _CleanupFailure:
        return cls(
            source=_CleanupFailureSource.BOUNDARY,
            reason=reason,
            attribution=attribution,
            point=MemoryCleanupFailurePoint.BOUNDARY,
            kind=kind,
        )

    @property
    def label(self) -> str:
        if self.source is _CleanupFailureSource.BOUNDARY:
            return "cleanup boundary"
        contribution_id = self.contribution_id
        if contribution_id is None:
            raise MemorySetupManagerError(
                "contribution cleanup failure is missing its contribution id"
            )
        return contribution_id


def _failure_observations(
    failures: list[_CleanupFailure],
) -> tuple[MemoryCleanupFailureObservation, ...]:
    counts: dict[
        tuple[
            MemoryCleanupFailurePoint,
            MemoryCleanupFailureKind,
            MemoryCleanupAttribution,
            MemoryCleanupFailureOperation | None,
            MemoryCleanupErrnoClass | None,
        ],
        int,
    ] = {}
    for failure in failures:
        identity = (
            failure.point,
            failure.kind,
            failure.attribution,
            failure.operation,
            failure.errno_class,
        )
        counts[identity] = counts.get(identity, 0) + 1
    return tuple(
        MemoryCleanupFailureObservation(
            point=point,
            kind=kind,
            attribution=attribution,
            occurrence_count=count,
            operation=operation,
            errno_class=errno_class,
        )
        for (point, kind, attribution, operation, errno_class), count in counts.items()
    )


class MemorySetupManager:
    """Materialize one plan with strict write-ahead and reverse cleanup semantics."""

    def __init__(
        self,
        appliers: tuple[MemoryContributionApplier, ...],
        *,
        cleanup_boundary_verifier: CleanupBoundaryVerifier | None = None,
    ) -> None:
        if not isinstance(appliers, tuple):
            raise MemorySetupManagerError("appliers must be an immutable tuple")
        if cleanup_boundary_verifier is not None and not isinstance(
            cleanup_boundary_verifier,
            CleanupBoundaryVerifier,
        ):
            raise MemorySetupManagerError(
                "cleanup_boundary_verifier must be a CleanupBoundaryVerifier"
            )
        by_contribution_type: dict[type[MemoryContribution], MemoryContributionApplier] = {}
        by_cleanup_key: dict[CleanupDescriptorKey, MemoryContributionApplier] = {}
        for applier in appliers:
            if not isinstance(applier, MemoryContributionApplier):
                raise MemorySetupManagerError(
                    "every registered applier must be a MemoryContributionApplier"
                )
            contribution_type = getattr(applier, "contribution_type", None)
            integration_point = getattr(applier, "integration_point", None)
            resource_kind = getattr(applier, "cleanup_resource_kind", None)
            if not isinstance(contribution_type, type):
                raise MemorySetupManagerError("applier contribution_type must be a type")
            if not isinstance(integration_point, MemoryIntegrationPoint):
                raise MemorySetupManagerError(
                    "applier integration_point must be a MemoryIntegrationPoint"
                )
            if not isinstance(resource_kind, MemoryCleanupResourceKind):
                raise MemorySetupManagerError(
                    "applier cleanup_resource_kind must be a MemoryCleanupResourceKind"
                )
            if contribution_type in by_contribution_type:
                raise MemorySetupManagerError(
                    f"duplicate contribution type registration: {contribution_type.__name__}"
                )
            cleanup_key = (integration_point, resource_kind)
            if cleanup_key in by_cleanup_key:
                raise MemorySetupManagerError(
                    "duplicate cleanup descriptor key registration: "
                    f"{integration_point.value}/{resource_kind.value}"
                )
            by_contribution_type[contribution_type] = applier
            by_cleanup_key[cleanup_key] = applier
        self._by_contribution_type = MappingProxyType(by_contribution_type)
        self._by_cleanup_key = MappingProxyType(by_cleanup_key)
        self._cleanup_boundary_verifier = cleanup_boundary_verifier

    def materialize(
        self,
        plan: MemorySetupPlan,
        *,
        journal_path: Path,
        apply_context: ContributionApplyContext,
        setup_phase_evidence_id: str,
        terminal_status_resolver: Callable[[], MemorySetupStatus] | None = None,
    ) -> AppliedMemorySetupRecord:
        """Apply a plan once, resolve the authoritative terminal clock, and seal evidence.

        The optional resolver runs after the final applied event is durable but before the journal
        seal. A lifecycle caller can therefore make its one authoritative end read without ever
        publishing a contradictory COMPLETE setup record first.
        """

        journal: AppliedMemorySetupJournal | None = None
        current_contribution_id = "not-started"
        try:
            self._validate_apply_context(
                coding_task_id=plan.coding_task_id,
                apply_context=apply_context,
            )
            journal = AppliedMemorySetupJournal(journal_path, plan)
            for contribution in plan.contributions:
                current_contribution_id = contribution.contribution_id
                applier = self._applier_for_contribution(contribution)
                prepared = applier.prepare(contribution, apply_context)
                self._validate_prepared_entry(contribution, applier, prepared)
                journal.prepare(prepared)
                applied = applier.apply(prepared, apply_context)
                self._validate_applied_result(prepared, applied)
                journal.mark_applied(
                    prepared.contribution_id,
                    applied_content_sha256=applied.applied_content_sha256,
                )
            current_contribution_id = "terminal-status"
            terminal_status = (
                MemorySetupStatus.COMPLETE
                if terminal_status_resolver is None
                else terminal_status_resolver()
            )
            if terminal_status not in (
                MemorySetupStatus.COMPLETE,
                MemorySetupStatus.PARTIAL_TIMEOUT,
            ):
                raise MemorySetupManagerError(
                    "terminal_status_resolver must return COMPLETE or PARTIAL_TIMEOUT"
                )
            return journal.seal(
                terminal_status,
                phase_evidence_id=setup_phase_evidence_id,
            )
        except HostDeadlineExpired as failure:
            self._raise_mechanism_setup_failure(
                journal=journal,
                plan=plan,
                status=MemorySetupStatus.PARTIAL_TIMEOUT,
                failed_contribution_id=current_contribution_id,
                failure=failure,
                setup_phase_evidence_id=setup_phase_evidence_id,
            )
        except MemoryContributionSetupError as failure:
            self._raise_mechanism_setup_failure(
                journal=journal,
                plan=plan,
                status=MemorySetupStatus.PARTIAL_FAILED,
                failed_contribution_id=current_contribution_id,
                failure=failure,
                setup_phase_evidence_id=setup_phase_evidence_id,
            )
        except Exception as failure:
            self._raise_harness_setup_failure(
                journal=journal,
                plan=plan,
                failed_contribution_id=current_contribution_id,
                failure=failure,
                setup_phase_evidence_id=setup_phase_evidence_id,
            )

    def rollback(
        self,
        setup: AppliedMemorySetupRecord,
        *,
        removal_context: ContributionRemovalContext,
        cleanup_phase_evidence_id: str,
    ) -> MemoryCleanupRecord:
        """Reverse a partial setup under the caller's independent cleanup deadline."""

        if setup.setup_status not in (
            MemorySetupStatus.PARTIAL_FAILED,
            MemorySetupStatus.PARTIAL_TIMEOUT,
        ):
            raise MemorySetupManagerError("rollback requires a partial setup record")
        self._validate_removal_context(setup.coding_task_id, removal_context)
        return self._remove_prepared_entries(
            setup,
            removal_context=removal_context,
            phase_evidence_id=cleanup_phase_evidence_id,
            successful_status=MemoryCleanupStatus.ROLLED_BACK,
        )

    def reconcile(
        self,
        setup: AppliedMemorySetupRecord,
        *,
        removal_context: ContributionRemovalContext,
        cleanup_phase_evidence_id: str,
    ) -> MemoryCleanupRecord:
        """Remove task-scoped surfaces while leaving durable state contents to their store."""

        if setup.setup_status is not MemorySetupStatus.COMPLETE:
            raise MemorySetupManagerError("normal reconciliation requires a complete setup record")
        self._validate_removal_context(setup.coding_task_id, removal_context)
        return self._remove_prepared_entries(
            setup,
            removal_context=removal_context,
            phase_evidence_id=cleanup_phase_evidence_id,
            successful_status=MemoryCleanupStatus.CLEANED,
        )

    def _raise_mechanism_setup_failure(
        self,
        *,
        journal: AppliedMemorySetupJournal | None,
        plan: MemorySetupPlan,
        status: MemorySetupStatus,
        failed_contribution_id: str,
        failure: BaseException,
        setup_phase_evidence_id: str,
    ) -> NoReturn:
        if journal is None:
            setup_record = self._empty_partial_record(
                plan,
                status=status,
                phase_evidence_id=setup_phase_evidence_id,
            )
        else:
            try:
                setup_record = journal.seal(
                    status,
                    phase_evidence_id=setup_phase_evidence_id,
                )
            except Exception as journal_failure:
                setup_record = journal.partial_record(
                    status,
                    phase_evidence_id=setup_phase_evidence_id,
                )
                mechanism_detail = str(failure) or type(failure).__name__
                journal_detail = str(journal_failure) or type(journal_failure).__name__
                raise MemorySetupHarnessFailed(
                    "memory setup harness could not seal a mechanism failure at contribution "
                    f"{failed_contribution_id}: {mechanism_detail}; journal: {journal_detail}",
                    failed_contribution_id=failed_contribution_id,
                    setup_record=setup_record,
                ) from journal_failure
        detail = str(failure) or type(failure).__name__
        raise MemorySetupTransactionFailed(
            f"memory setup failed at contribution {failed_contribution_id}: {detail}",
            failed_contribution_id=failed_contribution_id,
            setup_record=setup_record,
        ) from failure

    def _raise_harness_setup_failure(
        self,
        *,
        journal: AppliedMemorySetupJournal | None,
        plan: MemorySetupPlan,
        failed_contribution_id: str,
        failure: BaseException,
        setup_phase_evidence_id: str,
    ) -> NoReturn:
        status = MemorySetupStatus.PARTIAL_FAILED
        if journal is None:
            setup_record = self._empty_partial_record(
                plan,
                status=status,
                phase_evidence_id=setup_phase_evidence_id,
            )
        elif isinstance(failure, MemorySetupJournalError):
            # A failed append may already be visible but not durably acknowledged. Appending a
            # second terminal event could corrupt an otherwise recoverable prefix, so expose only
            # the entries whose prepare fsync returned successfully.
            setup_record = journal.partial_record(
                status,
                phase_evidence_id=setup_phase_evidence_id,
            )
        else:
            try:
                setup_record = journal.seal(
                    status,
                    phase_evidence_id=setup_phase_evidence_id,
                )
            except Exception as journal_failure:
                setup_record = journal.partial_record(
                    status,
                    phase_evidence_id=setup_phase_evidence_id,
                )
                failure_detail = str(failure) or type(failure).__name__
                journal_detail = str(journal_failure) or type(journal_failure).__name__
                raise MemorySetupHarnessFailed(
                    "memory setup harness failed at contribution "
                    f"{failed_contribution_id}: {failure_detail}; journal: {journal_detail}",
                    failed_contribution_id=failed_contribution_id,
                    setup_record=setup_record,
                ) from journal_failure
        detail = str(failure) or type(failure).__name__
        raise MemorySetupHarnessFailed(
            f"memory setup harness failed at contribution {failed_contribution_id}: {detail}",
            failed_contribution_id=failed_contribution_id,
            setup_record=setup_record,
        ) from failure

    @staticmethod
    def _empty_partial_record(
        plan: MemorySetupPlan,
        *,
        status: MemorySetupStatus,
        phase_evidence_id: str,
    ) -> AppliedMemorySetupRecord:
        return AppliedMemorySetupRecord(
            mechanism_id=plan.mechanism_id,
            coding_task_id=plan.coding_task_id,
            entries=(),
            setup_status=status,
            phase_evidence_id=phase_evidence_id,
        )

    def _remove_prepared_entries(
        self,
        setup: AppliedMemorySetupRecord,
        *,
        removal_context: ContributionRemovalContext,
        phase_evidence_id: str,
        successful_status: MemoryCleanupStatus,
    ) -> MemoryCleanupRecord:
        removed: list[str] = []
        failures: list[_CleanupFailure] = []
        removal_deadline_expired = False
        for request in setup.removal_order:
            cleanup = request.cleanup_descriptor
            applier = self._by_cleanup_key.get((cleanup.integration_point, cleanup.resource_kind))
            if applier is None:
                failures.append(
                    _CleanupFailure.for_contribution(
                        cleanup.contribution_id,
                        reason=(
                            "no MemoryContributionApplier registered for cleanup descriptor "
                            f"{cleanup.integration_point.value}/{cleanup.resource_kind.value}"
                        ),
                        attribution=MemoryCleanupAttribution.HARNESS,
                        point=MemoryCleanupFailurePoint(cleanup.integration_point.value),
                        kind=MemoryCleanupFailureKind.APPLIER_MISSING,
                    )
                )
                continue
            try:
                result = applier.remove(request, removal_context)
            except MemoryContributionRemovalError as failure:
                failures.append(
                    _CleanupFailure.for_contribution(
                        cleanup.contribution_id,
                        reason=str(failure),
                        attribution=failure.attribution,
                        point=MemoryCleanupFailurePoint(cleanup.integration_point.value),
                        kind=MemoryCleanupFailureKind.CONTRIBUTION_REFUSED,
                    )
                )
            except HostDeadlineExpired as failure:
                removal_deadline_expired = True
                failures.append(
                    _CleanupFailure.for_contribution(
                        cleanup.contribution_id,
                        reason=str(failure) or "memory cleanup deadline expired",
                        attribution=MemoryCleanupAttribution.HARNESS,
                        point=MemoryCleanupFailurePoint(cleanup.integration_point.value),
                        kind=(MemoryCleanupFailureKind.CONTRIBUTION_DEADLINE_EXPIRED),
                    )
                )
                break
            except MemoryCleanupOperationError as failure:
                failures.append(
                    _CleanupFailure.for_contribution(
                        cleanup.contribution_id,
                        reason=failure.operation.value,
                        attribution=MemoryCleanupAttribution.HARNESS,
                        point=MemoryCleanupFailurePoint(cleanup.integration_point.value),
                        kind=MemoryCleanupFailureKind.CONTRIBUTION_EXCEPTION,
                        operation=failure.operation,
                        errno_class=failure.errno_class,
                    )
                )
            except Exception as failure:
                failures.append(
                    _CleanupFailure.for_contribution(
                        cleanup.contribution_id,
                        reason=str(failure) or type(failure).__name__,
                        attribution=MemoryCleanupAttribution.HARNESS,
                        point=MemoryCleanupFailurePoint(cleanup.integration_point.value),
                        kind=MemoryCleanupFailureKind.CONTRIBUTION_EXCEPTION,
                    )
                )
            else:
                if not isinstance(result, RemovedContribution):
                    failures.append(
                        _CleanupFailure.for_contribution(
                            cleanup.contribution_id,
                            reason=(
                                "MemoryContributionApplier.remove must return "
                                "RemovedContribution"
                            ),
                            attribution=MemoryCleanupAttribution.HARNESS,
                            point=MemoryCleanupFailurePoint(cleanup.integration_point.value),
                            kind=(MemoryCleanupFailureKind.CONTRIBUTION_RESULT_INVALID),
                        )
                    )
                elif result.contribution_id != cleanup.contribution_id:
                    failures.append(
                        _CleanupFailure.for_contribution(
                            cleanup.contribution_id,
                            reason=("removed contribution id differs from cleanup descriptor"),
                            attribution=MemoryCleanupAttribution.HARNESS,
                            point=MemoryCleanupFailurePoint(cleanup.integration_point.value),
                            kind=(MemoryCleanupFailureKind.CONTRIBUTION_ID_MISMATCH),
                        )
                    )
                else:
                    removed.append(cleanup.contribution_id)
        if self._cleanup_boundary_verifier is not None and not removal_deadline_expired:
            try:
                verification = self._cleanup_boundary_verifier.verify(removal_context)
                if type(verification) is not CleanupBoundaryVerified:
                    raise MemorySetupManagerError(
                        "CleanupBoundaryVerifier.verify must return " "CleanupBoundaryVerified"
                    )
            except MemoryContributionRemovalError as failure:
                failures.append(
                    _CleanupFailure.for_boundary(
                        reason=str(failure),
                        attribution=failure.attribution,
                        kind=MemoryCleanupFailureKind.BOUNDARY_REFUSED,
                    )
                )
            except HostDeadlineExpired as failure:
                failures.append(
                    _CleanupFailure.for_boundary(
                        reason=str(failure) or "memory cleanup deadline expired",
                        attribution=MemoryCleanupAttribution.HARNESS,
                        kind=MemoryCleanupFailureKind.BOUNDARY_DEADLINE_EXPIRED,
                    )
                )
            except Exception as failure:
                failures.append(
                    _CleanupFailure.for_boundary(
                        reason=str(failure) or type(failure).__name__,
                        attribution=MemoryCleanupAttribution.HARNESS,
                        kind=(
                            MemoryCleanupFailureKind.BOUNDARY_RESULT_INVALID
                            if isinstance(failure, MemorySetupManagerError)
                            else MemoryCleanupFailureKind.BOUNDARY_EXCEPTION
                        ),
                    )
                )
        if failures:
            attribution_priority = {
                MemoryCleanupAttribution.MECHANISM: 1,
                MemoryCleanupAttribution.PROTOCOL_DIVERGENCE: 2,
                MemoryCleanupAttribution.HARNESS: 3,
            }
            authoritative_attribution = max(
                failures,
                key=lambda failure: attribution_priority[failure.attribution],
            ).attribution
            return MemoryCleanupRecord(
                mechanism_id=setup.mechanism_id,
                coding_task_id=setup.coding_task_id,
                status=MemoryCleanupStatus.CLEANUP_FAILED,
                removed_contribution_ids=tuple(removed),
                attribution=authoritative_attribution,
                phase_evidence_id=phase_evidence_id,
                reason="; ".join(f"{failure.label}: {failure.reason}" for failure in failures),
                failure_observations=_failure_observations(failures),
            )
        return MemoryCleanupRecord(
            mechanism_id=setup.mechanism_id,
            coding_task_id=setup.coding_task_id,
            status=successful_status,
            removed_contribution_ids=tuple(removed),
            attribution=MemoryCleanupAttribution.HARNESS,
            phase_evidence_id=phase_evidence_id,
        )

    def _applier_for_contribution(
        self,
        contribution: MemoryContribution,
    ) -> MemoryContributionApplier:
        contribution_type = type(contribution)
        try:
            return self._by_contribution_type[contribution_type]
        except KeyError as error:
            raise MemorySetupManagerError(
                "no MemoryContributionApplier registered for exact contribution type "
                f"{contribution_type.__name__}"
            ) from error

    @staticmethod
    def _validate_prepared_entry(
        contribution: MemoryContribution,
        applier: MemoryContributionApplier,
        prepared: PreparedContributionRecordEntry,
    ) -> None:
        if not isinstance(prepared, PreparedContributionRecordEntry):
            raise MemorySetupManagerError(
                "MemoryContributionApplier.prepare must return PreparedContributionRecordEntry"
            )
        if prepared.contribution_id != contribution.contribution_id:
            raise MemorySetupManagerError("prepared contribution id differs from declaration")
        if prepared.integration_point is not contribution.integration_point:
            raise MemorySetupManagerError("prepared integration point differs from declaration")
        descriptor = prepared.cleanup_descriptor
        if descriptor.resource_kind is not applier.cleanup_resource_kind:
            raise MemorySetupManagerError(
                "prepared cleanup resource kind differs from applier registration"
            )
        if descriptor.integration_point is not applier.integration_point:
            raise MemorySetupManagerError(
                "prepared cleanup integration point differs from applier registration"
            )
        if (
            applier.integration_point is MemoryIntegrationPoint.AGENT_TOOLS
            and prepared.authoritative_tool_descriptor is None
        ):
            raise MemorySetupManagerError(
                "agent tool contributions require an authoritative mediator descriptor"
            )

    @staticmethod
    def _validate_applied_result(
        prepared: PreparedContributionRecordEntry,
        applied: AppliedContributionResult,
    ) -> None:
        if not isinstance(applied, AppliedContributionResult):
            raise MemorySetupManagerError(
                "MemoryContributionApplier.apply must return AppliedContributionResult"
            )
        if applied.contribution_id != prepared.contribution_id:
            raise MemorySetupManagerError("applied contribution id differs from prepared entry")

    @staticmethod
    def _validate_apply_context(
        *,
        coding_task_id: str,
        apply_context: ContributionApplyContext,
    ) -> None:
        apply_run_id = getattr(apply_context, "benchmark_run_id", None)
        if not isinstance(apply_run_id, str) or not apply_run_id:
            raise MemorySetupManagerError(
                "apply context benchmark_run_id must be a non-empty string"
            )
        if getattr(apply_context, "coding_task_id", None) != coding_task_id:
            raise MemorySetupManagerError("apply context coding_task_id differs from setup plan")

    @staticmethod
    def _validate_removal_context(
        coding_task_id: str,
        removal_context: ContributionRemovalContext,
    ) -> None:
        benchmark_run_id = getattr(removal_context, "benchmark_run_id", None)
        if not isinstance(benchmark_run_id, str) or not benchmark_run_id:
            raise MemorySetupManagerError(
                "removal context benchmark_run_id must be a non-empty string"
            )
        if getattr(removal_context, "coding_task_id", None) != coding_task_id:
            raise MemorySetupManagerError(
                "removal context coding_task_id differs from setup record"
            )
