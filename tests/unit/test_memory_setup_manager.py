from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

import pytest

from agent_memory_lab.execution.host_deadline import HostDeadlineExpired
from agent_memory_lab.memory.setup_journal import AppliedMemorySetupJournal
from agent_memory_lab.memory.setup_manager import (
    AppliedContributionResult,
    CleanupBoundaryVerified,
    CleanupBoundaryVerifier,
    ContributionRemovalContext,
    MemoryContributionApplier,
    MemoryContributionRemovalError,
    MemoryContributionSetupError,
    MemorySetupHarnessFailed,
    MemorySetupManager,
    MemorySetupManagerError,
    MemorySetupTransactionFailed,
    RemovedContribution,
)
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.memory import (
    ContributionCleanupDescriptor,
    ContributionRemovalRequest,
    MemoryAuditPolicy,
    MemoryCleanupAttribution,
    MemoryCleanupFailureKind,
    MemoryCleanupFailurePoint,
    MemoryCleanupResourceKind,
    MemoryCleanupStatus,
    MemoryIntegrationPoint,
    MemorySetupPlan,
    MemorySetupStatus,
    PreparedContributionRecordEntry,
)


@dataclass(frozen=True)
class SyntheticWorkspaceOverlay:
    contribution_id: str
    integration_point: MemoryIntegrationPoint = MemoryIntegrationPoint.WORKSPACE_ASSETS


@dataclass(frozen=True)
class SyntheticDurableMount:
    contribution_id: str
    integration_point: MemoryIntegrationPoint = MemoryIntegrationPoint.DURABLE_STATE


@dataclass(frozen=True)
class SyntheticSkillBundle:
    contribution_id: str
    integration_point: MemoryIntegrationPoint = MemoryIntegrationPoint.AGENT_SKILLS


@dataclass(frozen=True)
class ChildWorkspaceOverlay(SyntheticWorkspaceOverlay):
    pass


@dataclass
class SyntheticApplyContext:
    benchmark_run_id: str
    coding_task_id: str
    journal_path: Path
    surface_root: Path
    events: list[str]


@dataclass
class SyntheticRemovalContext:
    benchmark_run_id: str
    coding_task_id: str
    surface_root: Path
    events: list[str]
    requests: list[ContributionRemovalRequest]


class SyntheticCleanupBoundaryVerifier(CleanupBoundaryVerifier):
    def __init__(self, events: list[str], *, return_valid_evidence: bool = True) -> None:
        self._events = events
        self._return_valid_evidence = return_valid_evidence

    def verify(
        self,
        context: ContributionRemovalContext,
    ) -> CleanupBoundaryVerified:
        del context
        self._events.append("verify-cleanup-boundary")
        if self._return_valid_evidence:
            return CleanupBoundaryVerified()
        return False  # type: ignore[return-value]


class SyntheticApplier(MemoryContributionApplier):
    def __init__(
        self,
        *,
        contribution_type: (
            type[SyntheticWorkspaceOverlay]
            | type[SyntheticDurableMount]
            | type[SyntheticSkillBundle]
        ),
        integration_point: MemoryIntegrationPoint,
        resource_kind: MemoryCleanupResourceKind,
        fail_apply: BaseException | None = None,
        removal_error: BaseException | None = None,
    ) -> None:
        self.contribution_type = contribution_type
        self.integration_point = integration_point
        self.cleanup_resource_kind = resource_kind
        self._fail_apply = fail_apply
        self._removal_error = removal_error

    def prepare(
        self,
        contribution: SyntheticWorkspaceOverlay | SyntheticDurableMount | SyntheticSkillBundle,
        context: SyntheticApplyContext,
    ) -> PreparedContributionRecordEntry:
        context.events.append(f"prepare:{contribution.contribution_id}")
        return PreparedContributionRecordEntry(
            contribution_id=contribution.contribution_id,
            integration_point=contribution.integration_point,
            owner="synthetic",
            cleanup_descriptor=ContributionCleanupDescriptor(
                contribution_id=contribution.contribution_id,
                integration_point=contribution.integration_point,
                resource_kind=self.cleanup_resource_kind,
                resource_id=f"surface:{contribution.contribution_id}",
                owner="synthetic",
                prior_content_sha256=None,
            ),
        )

    def apply(
        self,
        prepared: PreparedContributionRecordEntry,
        context: SyntheticApplyContext,
    ) -> AppliedContributionResult:
        persisted_events = [
            json.loads(line)["event_type"]
            for line in context.journal_path.read_text(encoding="utf-8").splitlines()
        ]
        assert persisted_events[-1] == "ContributionPrepared"
        context.events.append(f"apply:{prepared.contribution_id}")
        surface = context.surface_root / prepared.contribution_id
        surface.parent.mkdir(parents=True, exist_ok=True)
        surface.write_text("installed", encoding="utf-8")
        if self._fail_apply is not None:
            raise self._fail_apply
        return AppliedContributionResult(
            contribution_id=prepared.contribution_id,
            applied_content_sha256="1" * 64,
        )

    def remove(
        self,
        request: ContributionRemovalRequest,
        context: SyntheticRemovalContext,
    ) -> RemovedContribution:
        context.requests.append(request)
        cleanup = request.cleanup_descriptor
        context.events.append(f"remove:{cleanup.contribution_id}")
        if self._removal_error is not None:
            raise self._removal_error
        (context.surface_root / cleanup.contribution_id).unlink(missing_ok=True)
        return RemovedContribution(cleanup.contribution_id)


class DurableStateApplier(SyntheticApplier):
    def apply(
        self,
        prepared: PreparedContributionRecordEntry,
        context: SyntheticApplyContext,
    ) -> AppliedContributionResult:
        persisted_events = [
            json.loads(line)["event_type"]
            for line in context.journal_path.read_text(encoding="utf-8").splitlines()
        ]
        assert persisted_events[-1] == "ContributionPrepared"
        context.events.append(f"apply:{prepared.contribution_id}")
        (context.surface_root / "bindings").mkdir(parents=True, exist_ok=True)
        (context.surface_root / "bindings" / prepared.contribution_id).write_text(
            "mounted", encoding="utf-8"
        )
        (context.surface_root / "state").mkdir(parents=True, exist_ok=True)
        (context.surface_root / "state" / "learned.txt").write_text("learned", encoding="utf-8")
        return AppliedContributionResult(
            contribution_id=prepared.contribution_id,
            applied_content_sha256="2" * 64,
        )

    def remove(
        self,
        request: ContributionRemovalRequest,
        context: SyntheticRemovalContext,
    ) -> RemovedContribution:
        context.requests.append(request)
        cleanup = request.cleanup_descriptor
        context.events.append(f"remove:{cleanup.contribution_id}")
        (context.surface_root / "bindings" / cleanup.contribution_id).unlink(missing_ok=True)
        return RemovedContribution(cleanup.contribution_id)


def _plan(
    *contributions: SyntheticWorkspaceOverlay | SyntheticDurableMount | SyntheticSkillBundle,
) -> MemorySetupPlan:
    capabilities = frozenset(
        {AgentCapability.SKILLS}
        if any(
            contribution.integration_point is MemoryIntegrationPoint.AGENT_SKILLS
            for contribution in contributions
        )
        else ()
    )
    return MemorySetupPlan(
        mechanism_id="synthetic",
        coding_task_id="task-1",
        contributions=tuple(contributions),
        state_scopes=(),
        required_agent_capabilities=capabilities,
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )


def _contexts(
    tmp_path: Path,
    journal_path: Path,
    events: list[str],
) -> tuple[SyntheticApplyContext, SyntheticRemovalContext]:
    return (
        SyntheticApplyContext(
            benchmark_run_id="run-1",
            coding_task_id="task-1",
            journal_path=journal_path,
            surface_root=tmp_path / "surfaces",
            events=events,
        ),
        SyntheticRemovalContext(
            benchmark_run_id="run-1",
            coding_task_id="task-1",
            surface_root=tmp_path / "surfaces",
            events=events,
            requests=[],
        ),
    )


def test_materialize_writes_prepare_before_side_effect_and_apply_after_success(
    tmp_path: Path,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, _ = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(
        (
            SyntheticApplier(
                contribution_type=SyntheticWorkspaceOverlay,
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
            ),
        )
    )

    setup = manager.materialize(
        _plan(SyntheticWorkspaceOverlay("overlay")),
        journal_path=journal_path,
        apply_context=apply_context,
        setup_phase_evidence_id="task-1:setup:evidence",
    )

    assert setup.setup_status is MemorySetupStatus.COMPLETE
    assert setup.entries[0].prepared_sequence_number == 2
    assert setup.entries[0].applied_sequence_number == 3
    assert setup.entries[0].applied_content_sha256 == "1" * 64
    assert events == ["prepare:overlay", "apply:overlay"]
    assert [
        json.loads(line)["event_type"]
        for line in journal_path.read_text(encoding="utf-8").splitlines()
    ] == [
        "SetupJournalOpened",
        "ContributionPrepared",
        "ContributionApplied",
        "SetupJournalSealed",
    ]


def test_authoritative_terminal_status_is_resolved_after_apply_before_journal_seal(
    tmp_path: Path,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, _ = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(
        (
            SyntheticApplier(
                contribution_type=SyntheticWorkspaceOverlay,
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
            ),
        )
    )

    def resolve_terminal_status() -> MemorySetupStatus:
        persisted_event_types = [
            json.loads(line)["event_type"]
            for line in journal_path.read_text(encoding="utf-8").splitlines()
        ]
        assert persisted_event_types[-1] == "ContributionApplied"
        events.append("resolve-terminal-status")
        return MemorySetupStatus.PARTIAL_TIMEOUT

    setup = manager.materialize(
        _plan(SyntheticWorkspaceOverlay("overlay")),
        journal_path=journal_path,
        apply_context=apply_context,
        setup_phase_evidence_id="task-1:setup:evidence",
        terminal_status_resolver=resolve_terminal_status,
    )

    assert setup.setup_status is MemorySetupStatus.PARTIAL_TIMEOUT
    assert events == ["prepare:overlay", "apply:overlay", "resolve-terminal-status"]
    assert [
        json.loads(line)["event_type"]
        for line in journal_path.read_text(encoding="utf-8").splitlines()
    ] == [
        "SetupJournalOpened",
        "ContributionPrepared",
        "ContributionApplied",
        "SetupJournalSealed",
    ]


def test_empty_plan_needs_no_applier_and_reconciles_without_a_surface(tmp_path: Path) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, removal_context = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(())

    setup = manager.materialize(
        _plan(),
        journal_path=journal_path,
        apply_context=apply_context,
        setup_phase_evidence_id="task-1:setup:evidence",
    )
    cleanup = manager.reconcile(
        setup,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:cleanup:evidence",
    )

    assert setup.setup_status is MemorySetupStatus.COMPLETE
    assert setup.entries == ()
    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert cleanup.removed_contribution_ids == ()
    assert events == []


@pytest.mark.parametrize(
    ("failure", "expected_status"),
    [
        (MemoryContributionSetupError("apply failed"), MemorySetupStatus.PARTIAL_FAILED),
        (HostDeadlineExpired("setup deadline expired"), MemorySetupStatus.PARTIAL_TIMEOUT),
    ],
)
def test_partial_apply_failure_seals_record_then_rolls_back_every_prepared_surface(
    tmp_path: Path,
    failure: BaseException,
    expected_status: MemorySetupStatus,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, removal_context = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(
        (
            SyntheticApplier(
                contribution_type=SyntheticWorkspaceOverlay,
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
            ),
            SyntheticApplier(
                contribution_type=SyntheticDurableMount,
                integration_point=MemoryIntegrationPoint.DURABLE_STATE,
                resource_kind=MemoryCleanupResourceKind.MOUNT,
                fail_apply=failure,
            ),
        )
    )

    with pytest.raises(MemorySetupTransactionFailed) as captured:
        manager.materialize(
            _plan(
                SyntheticWorkspaceOverlay("first"),
                SyntheticDurableMount("second"),
            ),
            journal_path=journal_path,
            apply_context=apply_context,
            setup_phase_evidence_id="task-1:setup:evidence",
        )

    transaction = captured.value
    assert events == [
        "prepare:first",
        "apply:first",
        "prepare:second",
        "apply:second",
    ]
    cleanup = manager.rollback(
        transaction.setup_record,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:rollback:evidence",
    )
    assert transaction.setup_record.setup_status is expected_status
    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert cleanup.removed_contribution_ids == ("second", "first")
    assert tuple(
        (request.cleanup_descriptor.contribution_id, request.was_applied)
        for request in removal_context.requests
    ) == (("second", False), ("first", True))
    assert events == [
        "prepare:first",
        "apply:first",
        "prepare:second",
        "apply:second",
        "remove:second",
        "remove:first",
    ]
    assert not (tmp_path / "surfaces" / "first").exists()
    assert not (tmp_path / "surfaces" / "second").exists()
    assert transaction.__cause__ is failure
    persisted = [
        json.loads(line)["event_type"]
        for line in journal_path.read_text(encoding="utf-8").splitlines()
    ]
    assert persisted == [
        "SetupJournalOpened",
        "ContributionPrepared",
        "ContributionApplied",
        "ContributionPrepared",
        "SetupJournalSealed",
    ]


def test_unexpected_applier_failure_is_typed_as_harness_with_rollback_record(
    tmp_path: Path,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, removal_context = _contexts(tmp_path, journal_path, events)
    unexpected_failure = RuntimeError("unexpected adapter failure")
    manager = MemorySetupManager(
        (
            SyntheticApplier(
                contribution_type=SyntheticWorkspaceOverlay,
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
                fail_apply=unexpected_failure,
            ),
        )
    )

    with pytest.raises(MemorySetupHarnessFailed) as captured:
        manager.materialize(
            _plan(SyntheticWorkspaceOverlay("overlay")),
            journal_path=journal_path,
            apply_context=apply_context,
            setup_phase_evidence_id="task-1:setup:evidence",
        )

    failure = captured.value
    assert failure.__cause__ is unexpected_failure
    assert failure.failed_contribution_id == "overlay"
    assert [entry.contribution_id for entry in failure.setup_record.entries] == ["overlay"]
    assert failure.setup_record.setup_status is MemorySetupStatus.PARTIAL_FAILED
    cleanup = manager.rollback(
        failure.setup_record,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:rollback:evidence",
    )
    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert not (tmp_path / "surfaces" / "overlay").exists()


def test_journal_fsync_failure_is_harness_failure_with_exact_prepared_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, removal_context = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(
        (
            SyntheticApplier(
                contribution_type=SyntheticWorkspaceOverlay,
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
            ),
        )
    )
    regular_file_fsyncs = 0
    real_fsync = os.fsync

    def fail_applied_event_fsync(file_descriptor: int) -> None:
        nonlocal regular_file_fsyncs
        if stat.S_ISREG(os.fstat(file_descriptor).st_mode):
            regular_file_fsyncs += 1
            if regular_file_fsyncs == 3:
                raise OSError("simulated journal fsync failure")
        real_fsync(file_descriptor)

    monkeypatch.setattr(os, "fsync", fail_applied_event_fsync)

    with pytest.raises(
        MemorySetupHarnessFailed,
        match="simulated journal fsync failure",
    ) as captured:
        manager.materialize(
            _plan(SyntheticWorkspaceOverlay("overlay")),
            journal_path=journal_path,
            apply_context=apply_context,
            setup_phase_evidence_id="task-1:setup:evidence",
        )

    setup = captured.value.setup_record
    assert setup.setup_status is MemorySetupStatus.PARTIAL_FAILED
    assert [entry.contribution_id for entry in setup.entries] == ["overlay"]
    assert setup.entries[0].applied_sequence_number is None
    cleanup = manager.rollback(
        setup,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:rollback:evidence",
    )
    assert cleanup.removed_contribution_ids == ("overlay",)
    assert not (tmp_path / "surfaces" / "overlay").exists()


def test_missing_applier_registry_is_harness_failure_not_mechanism_failure(
    tmp_path: Path,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, _ = _contexts(tmp_path, journal_path, events)

    with pytest.raises(MemorySetupHarnessFailed, match="no MemoryContributionApplier") as captured:
        MemorySetupManager(()).materialize(
            _plan(SyntheticWorkspaceOverlay("overlay")),
            journal_path=journal_path,
            apply_context=apply_context,
            setup_phase_evidence_id="task-1:setup:evidence",
        )

    assert captured.value.setup_record.entries == ()
    assert captured.value.setup_record.setup_status is MemorySetupStatus.PARTIAL_FAILED


def test_recovered_rollback_is_idempotent_and_never_expands_beyond_wal_prepares(
    tmp_path: Path,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    _, removal_context = _contexts(tmp_path, journal_path, events)
    journal = AppliedMemorySetupJournal(
        journal_path,
        _plan(
            SyntheticWorkspaceOverlay("prepared"),
            SyntheticWorkspaceOverlay("not-prepared"),
        ),
    )
    journal.prepare(
        PreparedContributionRecordEntry(
            contribution_id="prepared",
            integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
            owner="synthetic",
            cleanup_descriptor=ContributionCleanupDescriptor(
                contribution_id="prepared",
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
                resource_id="surface:prepared",
                owner="synthetic",
                prior_content_sha256=None,
            ),
        )
    )
    surfaces = tmp_path / "surfaces"
    surfaces.mkdir()
    (surfaces / "prepared").write_text("installed", encoding="utf-8")
    (surfaces / "not-prepared").write_text("must-not-be-scanned", encoding="utf-8")
    recovered = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
        interrupted_phase_evidence_id="task-1:recovered-setup:evidence",
    )
    manager = MemorySetupManager(
        (
            SyntheticApplier(
                contribution_type=SyntheticWorkspaceOverlay,
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
            ),
        )
    )

    first_cleanup = manager.rollback(
        recovered,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:first-rollback:evidence",
    )
    recovered_again = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
    )
    second_cleanup = manager.rollback(
        recovered_again,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:second-rollback:evidence",
    )

    assert recovered_again == recovered
    assert first_cleanup.removed_contribution_ids == ("prepared",)
    assert second_cleanup.removed_contribution_ids == ("prepared",)
    assert [event for event in events if event.startswith("remove:")] == [
        "remove:prepared",
        "remove:prepared",
    ]
    assert (surfaces / "not-prepared").read_text(encoding="utf-8") == "must-not-be-scanned"


def test_reconcile_removes_task_binding_but_preserves_durable_state(tmp_path: Path) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, removal_context = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(
        (
            DurableStateApplier(
                contribution_type=SyntheticDurableMount,
                integration_point=MemoryIntegrationPoint.DURABLE_STATE,
                resource_kind=MemoryCleanupResourceKind.MOUNT,
            ),
        )
    )
    setup = manager.materialize(
        _plan(SyntheticDurableMount("state-mount")),
        journal_path=journal_path,
        apply_context=apply_context,
        setup_phase_evidence_id="task-1:setup:evidence",
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:cleanup:evidence",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert cleanup.removed_contribution_ids == ("state-mount",)
    assert not (tmp_path / "surfaces" / "bindings" / "state-mount").exists()
    assert (tmp_path / "surfaces" / "state" / "learned.txt").read_text(
        encoding="utf-8"
    ) == "learned"
    assert setup.setup_status is MemorySetupStatus.COMPLETE


def test_cleanup_failure_is_attributed_and_does_not_skip_remaining_reverse_cleanup(
    tmp_path: Path,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, removal_context = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(
        (
            SyntheticApplier(
                contribution_type=SyntheticWorkspaceOverlay,
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
            ),
            SyntheticApplier(
                contribution_type=SyntheticDurableMount,
                integration_point=MemoryIntegrationPoint.DURABLE_STATE,
                resource_kind=MemoryCleanupResourceKind.MOUNT,
                removal_error=MemoryContributionRemovalError(
                    "mechanism refused cleanup",
                    attribution=MemoryCleanupAttribution.MECHANISM,
                ),
            ),
        )
    )
    setup = manager.materialize(
        _plan(
            SyntheticWorkspaceOverlay("first"),
            SyntheticDurableMount("second"),
        ),
        journal_path=journal_path,
        apply_context=apply_context,
        setup_phase_evidence_id="task-1:setup:evidence",
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:cleanup:evidence",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.MECHANISM
    assert cleanup.removed_contribution_ids == ("first",)
    assert cleanup.reason == "second: mechanism refused cleanup"
    assert events[-2:] == ["remove:second", "remove:first"]
    assert (tmp_path / "surfaces" / "second").exists()
    assert not (tmp_path / "surfaces" / "first").exists()


def test_any_harness_cleanup_failure_dominates_an_earlier_protocol_divergence(
    tmp_path: Path,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, removal_context = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(
        (
            SyntheticApplier(
                contribution_type=SyntheticWorkspaceOverlay,
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
                removal_error=RuntimeError("harness removal failed"),
            ),
            SyntheticApplier(
                contribution_type=SyntheticDurableMount,
                integration_point=MemoryIntegrationPoint.DURABLE_STATE,
                resource_kind=MemoryCleanupResourceKind.MOUNT,
                removal_error=MemoryContributionRemovalError(
                    "managed surface diverged",
                    attribution=MemoryCleanupAttribution.PROTOCOL_DIVERGENCE,
                ),
            ),
        )
    )
    setup = manager.materialize(
        _plan(
            SyntheticWorkspaceOverlay("first"),
            SyntheticDurableMount("second"),
        ),
        journal_path=journal_path,
        apply_context=apply_context,
        setup_phase_evidence_id="task-1:setup:evidence",
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:cleanup:evidence",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.HARNESS
    assert cleanup.removed_contribution_ids == ()
    assert cleanup.reason == ("second: managed surface diverged; first: harness removal failed")
    assert tuple(
        (item.point, item.kind, item.attribution, item.occurrence_count)
        for item in cleanup.failure_observations
    ) == (
        (
            MemoryCleanupFailurePoint.DURABLE_STATE,
            MemoryCleanupFailureKind.CONTRIBUTION_REFUSED,
            MemoryCleanupAttribution.PROTOCOL_DIVERGENCE,
            1,
        ),
        (
            MemoryCleanupFailurePoint.WORKSPACE_ASSETS,
            MemoryCleanupFailureKind.CONTRIBUTION_EXCEPTION,
            MemoryCleanupAttribution.HARNESS,
            1,
        ),
    )
    assert events[-2:] == ["remove:second", "remove:first"]


def test_cleanup_deadline_stops_without_claiming_unattempted_removals(tmp_path: Path) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, removal_context = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(
        (
            SyntheticApplier(
                contribution_type=SyntheticWorkspaceOverlay,
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
            ),
            SyntheticApplier(
                contribution_type=SyntheticDurableMount,
                integration_point=MemoryIntegrationPoint.DURABLE_STATE,
                resource_kind=MemoryCleanupResourceKind.MOUNT,
            ),
            SyntheticApplier(
                contribution_type=SyntheticSkillBundle,
                integration_point=MemoryIntegrationPoint.AGENT_SKILLS,
                resource_kind=MemoryCleanupResourceKind.MANAGED_BLOCK,
                removal_error=HostDeadlineExpired("cleanup deadline expired"),
            ),
        ),
        cleanup_boundary_verifier=SyntheticCleanupBoundaryVerifier(events),
    )
    setup = manager.materialize(
        _plan(
            SyntheticWorkspaceOverlay("first"),
            SyntheticDurableMount("second"),
            SyntheticSkillBundle("third"),
        ),
        journal_path=journal_path,
        apply_context=apply_context,
        setup_phase_evidence_id="task-1:setup:evidence",
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:cleanup:evidence",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.HARNESS
    assert cleanup.removed_contribution_ids == ()
    assert cleanup.reason == "third: cleanup deadline expired"
    assert [event for event in events if event.startswith("remove:")] == ["remove:third"]
    assert "verify-cleanup-boundary" not in events
    assert (tmp_path / "surfaces" / "first").exists()
    assert (tmp_path / "surfaces" / "second").exists()
    assert (tmp_path / "surfaces" / "third").exists()


def test_cleanup_boundary_requires_exact_typed_positive_evidence(tmp_path: Path) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, removal_context = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(
        (),
        cleanup_boundary_verifier=SyntheticCleanupBoundaryVerifier(
            events,
            return_valid_evidence=False,
        ),
    )
    setup = manager.materialize(
        _plan(),
        journal_path=journal_path,
        apply_context=apply_context,
        setup_phase_evidence_id="task-1:setup:evidence",
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:cleanup:evidence",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.HARNESS
    assert cleanup.reason == (
        "cleanup boundary: CleanupBoundaryVerifier.verify must return " "CleanupBoundaryVerified"
    )
    assert tuple(
        (item.point, item.kind, item.attribution, item.occurrence_count)
        for item in cleanup.failure_observations
    ) == (
        (
            MemoryCleanupFailurePoint.BOUNDARY,
            MemoryCleanupFailureKind.BOUNDARY_RESULT_INVALID,
            MemoryCleanupAttribution.HARNESS,
            1,
        ),
    )
    assert events == ["verify-cleanup-boundary"]


def test_registry_dispatches_by_exact_contribution_type_and_rejects_subclasses(
    tmp_path: Path,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    events: list[str] = []
    apply_context, removal_context = _contexts(tmp_path, journal_path, events)
    manager = MemorySetupManager(
        (
            SyntheticApplier(
                contribution_type=SyntheticWorkspaceOverlay,
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                resource_kind=MemoryCleanupResourceKind.PATH,
            ),
        )
    )

    with pytest.raises(
        MemorySetupHarnessFailed,
        match=(
            "no MemoryContributionApplier registered for exact contribution type "
            "ChildWorkspaceOverlay"
        ),
    ) as captured:
        manager.materialize(
            _plan(ChildWorkspaceOverlay("child")),
            journal_path=journal_path,
            apply_context=apply_context,
            setup_phase_evidence_id="task-1:setup:evidence",
        )

    assert captured.value.setup_record.entries == ()
    cleanup = manager.rollback(
        captured.value.setup_record,
        removal_context=removal_context,
        cleanup_phase_evidence_id="task-1:rollback:evidence",
    )
    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert events == []


def test_registry_rejects_duplicate_contribution_and_cleanup_keys() -> None:
    first = SyntheticApplier(
        contribution_type=SyntheticWorkspaceOverlay,
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        resource_kind=MemoryCleanupResourceKind.PATH,
    )
    duplicate_type = SyntheticApplier(
        contribution_type=SyntheticWorkspaceOverlay,
        integration_point=MemoryIntegrationPoint.AGENT_SKILLS,
        resource_kind=MemoryCleanupResourceKind.PATH,
    )
    duplicate_cleanup_key = SyntheticApplier(
        contribution_type=SyntheticDurableMount,
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        resource_kind=MemoryCleanupResourceKind.PATH,
    )

    with pytest.raises(MemorySetupManagerError, match="duplicate contribution type"):
        MemorySetupManager((first, duplicate_type))
    with pytest.raises(MemorySetupManagerError, match="duplicate cleanup descriptor key"):
        MemorySetupManager((first, duplicate_cleanup_key))
