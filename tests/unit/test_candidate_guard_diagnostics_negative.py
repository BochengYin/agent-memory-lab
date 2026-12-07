"""Synthetic unsafe-entry diagnostics through the actual production boundary.

No benchmark assets, providers, Docker or credentials are involved. The guard,
source finisher, operation, supervisor and runtime observer are real.
"""
from __future__ import annotations

from dataclasses import replace
import copy
import hashlib
import json
from pathlib import Path, PurePosixPath
from threading import Event
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticCandidateEvidenceFailure,
    DiagnosticCandidateSnapshotFailureReason,
    DiagnosticExecutionFailed,
    DiagnosticExecutionFailureKind,
    LearningDiagnosticSupervisor,
)
from agent_memory_lab.execution.learning_production_adapters import DockerLearningDiagnosticOperation
from agent_memory_lab.experiment_orchestrator.learning_evaluation import LearningDiagnosticAttemptRequest
from agent_memory_lab.models import evaluation as model
from agent_memory_lab.models.agent import AgentPhaseResult, AgentPhaseTerminationReason
from agent_memory_lab.models.execution import AgentPhaseExitReason
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort, LearningPhasePolicy
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.workspace.manager import WorkspaceOverlayBinding
from tests.unit.test_candidate_snapshot_safety import _workspace_manager
from tests.unit.test_learning_production_adapters import (
    FakeTaskEnvironment, _agent_phase_evidence, _external_request,
)
from tests.unit.test_memory_probe_failure_observation import _observe, _owned_position


SENTINEL = "SYNTHETIC_PRIVATE_ENTRY_DO_NOT_EXPORT"
CONTENT = b"SYNTHETIC_PRIVATE_STAGED_CONTENT_DO_NOT_EXPORT"
ENTRY = "entry-" + SENTINEL


def _dto(branch="pre_snapshot_scan", digest="a" * 64, kind="symlink"):
    return model.CandidateSurfaceDiagnostic(
        branch=model.CandidateSurfaceDiagnosticBranch(branch),
        relative_path_sha256=digest,
        entry_kind=model.CandidateSurfaceEntryKind(kind),
    )


def _real_chain(tmp_path, monkeypatch, *, damage=None, overlay=None, target="outside-one",
                guard_origin=None):
    manager = _workspace_manager(tmp_path)
    if overlay is None:
        (manager.candidate_source / ENTRY).symlink_to("../" + target)
    else:
        relative = PurePosixPath(ENTRY + ".md")
        plan = manager.prepare_workspace_overlay(
            contribution_id="synthetic-diagnostic-overlay", target_paths=(relative,),
        )
        staged = tmp_path / "synthetic-staged-note"
        staged.write_bytes(b"synthetic-original-content")
        staged.chmod(0o444)
        manager.install_workspace_overlay(plan, bindings=(WorkspaceOverlayBinding(
            contribution_id=plan.contribution_id, source_path=staged,
            workspace_relative_target=relative,
            content_sha256=hashlib.sha256(b"synthetic-original-content").hexdigest(),
        ),))
        if overlay == "placeholder":
            placeholder = manager.candidate_source / relative
            placeholder.chmod(0o644)
            placeholder.write_bytes(CONTENT)
            placeholder.chmod(0o444)
        elif overlay == "content_hash":
            staged.chmod(0o644)
            staged.write_bytes(CONTENT)
            staged.chmod(0o444)
        else:
            raise AssertionError("finite synthetic overlay case required")

    guard_error = []
    actual_freeze = manager.freeze_evaluation_snapshot

    def observed_freeze(*args, **kwargs):
        try:
            return actual_freeze(*args, **kwargs)
        except model.GuardAssetDivergence as error:
            guard_error.append(error)
            if guard_origin is not None:
                object.__setattr__(error.evidence, "origin", guard_origin)
                object.__setattr__(error.evidence, "actor", (
                    IncidentActor.BENCHMARK
                    if guard_origin is model.GuardAssetDivergenceOrigin.PRISTINE_BUNDLE
                    else IncidentActor.UNKNOWN
                ))
            if damage is not None:
                original = getattr(error.evidence, "candidate_surface_diagnostic", None)
                object.__setattr__(error.evidence, "candidate_surface_diagnostic", damage(original))
            raise

    monkeypatch.setattr(manager, "freeze_evaluation_snapshot", observed_freeze)
    environment = FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL))
    position_holder = []
    request = LearningDiagnosticAttemptRequest(
        "attempt-1", 1, 1, None, LearningPhasePolicy(LearningPhaseEffort.MEDIUM, 10, None),
    )
    result = AgentPhaseResult("owned-session", "attempt-1", AgentPhaseTerminationReason.COMPLETED)
    operation = DockerLearningDiagnosticOperation(
        task_environment=environment, phase_request=_external_request(Event()),
        run_candidate=lambda _lease: result,
        finish_candidate=lambda candidate, evidence: position_holder[0]._finish_candidate(
            request, candidate, evidence,
        ),
    )
    position = _owned_position(operation)
    position._workspace = manager
    position._work_root = manager._work_root
    position_holder.append(position)
    failure = LearningDiagnosticSupervisor().supervise(
        operation, absolute_timeout_seconds=10, no_progress_timeout_seconds=10,
        control_operation_timeout_seconds=1,
        stop_lifecycle_evidence_id="synthetic-guard-diagnostic-negative-stop",
    )
    assert operation._done.wait(1)
    assert len(guard_error) == 1
    assert type(failure) is DiagnosticExecutionFailed
    assert failure.failure_kind is DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
    expected_reason = {
        None: DiagnosticCandidateSnapshotFailureReason.PROTECTED_CANDIDATE_SURFACE_DIVERGED,
        model.GuardAssetDivergenceOrigin.PRISTINE_BUNDLE: (
            DiagnosticCandidateSnapshotFailureReason.PRISTINE_BUNDLE_DIVERGED
        ),
        model.GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE: (
            DiagnosticCandidateSnapshotFailureReason.PROTECTED_VISIBLE_SURFACE_DIVERGED
        ),
    }[guard_origin]
    assert failure.candidate_snapshot_failure_reason is expected_reason
    assert type(operation.error) is DiagnosticCandidateEvidenceFailure
    assert guard_error[0].evidence.actor is (
        IncidentActor.BENCHMARK
        if guard_origin is model.GuardAssetDivergenceOrigin.PRISTINE_BUNDLE
        else IncidentActor.UNKNOWN
    )
    assert operation.phase_evidence is environment.lease.evidence
    return SimpleNamespace(position=position, operation=operation, failure=failure,
        original_error=operation.error, guard_error=guard_error[0])


def _observation(chain, **overrides):
    observed = _observe(chain.position, chain.operation, chain.failure, **overrides)
    serialized = json.dumps(observed, sort_keys=True)
    assert SENTINEL not in serialized
    assert CONTENT.decode() not in serialized
    assert hashlib.sha256(CONTENT).hexdigest() not in serialized
    assert chain.operation.error is chain.original_error
    return observed


def test_real_guard_projects_only_branch_path_digest_and_actual_kind(tmp_path, monkeypatch):
    chain = _real_chain(tmp_path, monkeypatch)
    assert SENTINEL in str(chain.guard_error)  # The real original error has raw context.
    observed = _observation(chain)
    detail = observed["operation"].get("candidate_surface_diagnostic")
    assert detail is not None  # Meaningful RED before the production relay exists.
    assert set(detail) == {"branch", "relative_path_sha256", "entry_kind"}
    assert detail["branch"] == "pre_snapshot_scan" and detail["entry_kind"] == "symlink"
    assert len(detail["relative_path_sha256"]) == 64
    assert detail["relative_path_sha256"] != hashlib.sha256(ENTRY.encode()).hexdigest()
    assert detail["relative_path_sha256"] != hashlib.sha256(str(chain.guard_error).encode()).hexdigest()


def test_path_digest_uses_lexical_relative_entry_not_root_or_link_target(tmp_path, monkeypatch):
    first = _observation(_real_chain(tmp_path / "one", monkeypatch, target="raw-target-one"))
    second = _observation(_real_chain(tmp_path / "two", monkeypatch, target="raw-target-two"))
    assert first["operation"]["candidate_surface_diagnostic"]["relative_path_sha256"] == (
        second["operation"]["candidate_surface_diagnostic"]["relative_path_sha256"]
    )
    assert "raw-target" not in json.dumps(first) + json.dumps(second)


@pytest.mark.parametrize("field,value", [
    ("branch", "pre_snapshot_scan/../../" + SENTINEL),
    ("entry_kind", "symlink:" + SENTINEL),
    ("relative_path_sha256", "../" + SENTINEL),
    ("relative_path_sha256", "/private/" + SENTINEL),
    ("relative_path_sha256", "A" * 64),
    ("relative_path_sha256", "a" * 63),
    ("relative_path_sha256", "a" * 65),
    ("relative_path_sha256", Path("../" + SENTINEL)),
])
def test_forged_dto_is_suppressed_through_real_finish_and_supervisor(
    tmp_path, monkeypatch, field, value,
):
    def corrupt(original):
        forged = copy.copy(original)
        object.__setattr__(forged, field, value)
        return forged
    chain = _real_chain(tmp_path, monkeypatch, damage=corrupt)
    observed = _observation(chain)
    assert observed["operation"].get("candidate_surface_diagnostic") is None
    assert observed["failure_kind"] == "candidate_snapshot"


def test_lookalike_dto_is_never_read_or_stringified(tmp_path, monkeypatch):
    class ToxicLookalike:
        def __getattribute__(self, name):
            raise AssertionError("foreign DTO attributes must not be consumed: " + SENTINEL)
        def __str__(self):
            raise AssertionError("foreign DTO must not be formatted")
    observed = _observation(_real_chain(tmp_path, monkeypatch, damage=lambda _old: ToxicLookalike()))
    assert observed["operation"].get("candidate_surface_diagnostic") is None


@pytest.mark.parametrize("owner", ["run", "task", "session", "inactive", "environment"])
def test_foreign_owner_never_releases_an_otherwise_valid_path_digest(tmp_path, monkeypatch, owner):
    chain = _real_chain(tmp_path, monkeypatch)
    actual_detail = chain.failure.candidate_surface_diagnostic
    assert actual_detail is not None
    digest = actual_detail.relative_path_sha256
    overrides = {}
    if owner == "run": overrides["run_id"] = "foreign-run"
    elif owner == "task": overrides["coding_task_id"] = "foreign-task"
    elif owner == "session": overrides["session_id"] = "foreign-session"
    elif owner == "inactive": chain.position._active_diagnostic_operation = object()
    elif owner == "environment": chain.position._task_environment = object()
    observed = _observation(chain, **overrides)
    assert observed["operation"] == {"status": "unavailable", "reason": "operation_identity_unproven"}
    assert digest not in json.dumps(observed)


def test_valid_but_mismatched_result_dto_cannot_release_a_foreign_digest(tmp_path, monkeypatch):
    chain = _real_chain(tmp_path, monkeypatch)
    foreign = _dto(digest="b" * 64)
    object.__setattr__(chain.failure, "candidate_surface_diagnostic", foreign)
    observed = _observation(chain)
    assert observed["operation"].get("candidate_surface_diagnostic") is None
    assert "b" * 64 not in json.dumps(observed)


def test_candidate_detail_does_not_flow_from_an_arbitrary_error_attribute(tmp_path, monkeypatch):
    chain = _real_chain(tmp_path, monkeypatch)
    actual = chain.failure.candidate_surface_diagnostic
    arbitrary = RuntimeError(SENTINEL)
    arbitrary.candidate_surface_diagnostic = actual
    chain.operation._error = arbitrary
    chain.original_error = arbitrary
    observed = _observation(chain)
    assert observed["operation"].get("candidate_surface_diagnostic") is None


def test_changed_failure_scope_suppresses_even_a_valid_owned_detail(tmp_path, monkeypatch):
    chain = _real_chain(tmp_path, monkeypatch)
    object.__setattr__(chain.failure, "failure_kind", DiagnosticExecutionFailureKind.CANDIDATE_TREE_HASH)
    object.__setattr__(chain.failure, "candidate_snapshot_failure_reason", None)
    observed = _observation(chain)
    assert observed["operation"].get("candidate_surface_diagnostic") is None


@pytest.mark.parametrize("damage,branch", [
    ("placeholder", "overlay_placeholder"), ("content_hash", "overlay_content_hash"),
])
def test_real_regular_overlay_failure_never_claims_symlink_or_leaks_content_hash(
    tmp_path, monkeypatch, damage, branch,
):
    observed = _observation(_real_chain(tmp_path, monkeypatch, overlay=damage))
    detail = observed["operation"]["candidate_surface_diagnostic"]
    assert detail["branch"] == branch
    assert detail["entry_kind"] == "regular_file"
    assert set(detail) == {"branch", "relative_path_sha256", "entry_kind"}


def test_projection_helper_revalidates_a_forged_instance_instead_of_trusting_frozen_type():
    diagnostic = _dto()
    object.__setattr__(diagnostic, "relative_path_sha256", "../../" + SENTINEL)
    assert model.candidate_surface_diagnostic_projection(diagnostic) is None


@pytest.mark.parametrize("origin", [
    model.GuardAssetDivergenceOrigin.PRISTINE_BUNDLE,
    model.GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE,
])
def test_foreign_guard_origin_drops_attached_dto_without_replacing_real_failure(
    tmp_path, monkeypatch, origin,
):
    chain = _real_chain(tmp_path, monkeypatch, guard_origin=origin)
    # A real guard emitted a valid detail; only its forged scope is now foreign.
    assert model.candidate_surface_diagnostic_projection(
        chain.guard_error.evidence.candidate_surface_diagnostic,
    ) is not None
    assert chain.original_error.candidate_surface_diagnostic is None
    assert chain.failure.candidate_surface_diagnostic is None
    observed = _observation(chain)
    assert observed["operation"].get("candidate_surface_diagnostic") is None


def test_adapter_drops_foreign_reason_dto_without_swallowing_the_failed_event():
    error = DiagnosticCandidateEvidenceFailure(
        DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT,
        candidate_snapshot_failure_reason=(
            DiagnosticCandidateSnapshotFailureReason.PRISTINE_BUNDLE_DIVERGED
        ),
    )
    error.candidate_surface_diagnostic = _dto()
    environment = FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL))

    def fail(_candidate, _evidence):
        raise error

    operation = DockerLearningDiagnosticOperation(
        task_environment=environment, phase_request=_external_request(Event()),
        run_candidate=lambda _lease: object(), finish_candidate=fail,
    )
    result = LearningDiagnosticSupervisor().supervise(
        operation, absolute_timeout_seconds=2, no_progress_timeout_seconds=2,
        control_operation_timeout_seconds=1,
        stop_lifecycle_evidence_id="synthetic-foreign-reason-dto-stop",
    )
    assert operation._done.wait(1)
    assert operation.error is error
    assert type(result) is DiagnosticExecutionFailed
    assert result.failure_kind is DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
    assert result.candidate_snapshot_failure_reason is (
        DiagnosticCandidateSnapshotFailureReason.PRISTINE_BUNDLE_DIVERGED
    )
    assert result.candidate_surface_diagnostic is None
    observed = _observe(_owned_position(operation), operation, result)
    assert observed["operation"].get("candidate_surface_diagnostic") is None
