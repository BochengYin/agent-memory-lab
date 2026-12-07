"""Real candidate freeze and supervised failure, without Docker or a provider."""
import hashlib
import json
from threading import Event

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticCandidateEvidenceFailure,
    DiagnosticCandidateSnapshotFailureReason,
    DiagnosticExecutionFailed,
    DiagnosticExecutionFailureKind,
    LearningDiagnosticSupervisor,
)
from agent_memory_lab.execution.learning_production_adapters import DockerLearningDiagnosticOperation
from agent_memory_lab.experiment_orchestrator.learning_evaluation import LearningDiagnosticAttemptRequest
from agent_memory_lab.models.agent import AgentPhaseResult, AgentPhaseTerminationReason
from agent_memory_lab.models.execution import AgentPhaseExitReason
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort, LearningPhasePolicy
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from agent_memory_lab.workspace import WorkspaceManager
from tests.unit.test_learning_production_adapters import FakeTaskEnvironment, _agent_phase_evidence, _external_request
from tests.unit.test_memory_probe_failure_observation import _observe, _owned_position
from tests.unit.test_workspace_manager import _write_two_task_scenario


def test_real_snapshot_failure_crosses_source_supervisor_and_safe_projection(tmp_path):
    scenario = load_repository_scenario(_write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset"))
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "work")
    materialized = manager.materialize_coding_task(task_position=1)
    sentinel = "synthetic-sensitive-entry-never-export"
    outside = tmp_path / "synthetic-sensitive-target-never-export"
    (materialized.candidate_source / sentinel).symlink_to(outside)
    environment = FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL))
    request = LearningDiagnosticAttemptRequest("attempt-1", 1, 1, None,
        LearningPhasePolicy(LearningPhaseEffort.MEDIUM, 10, 9))
    position = None
    operation = DockerLearningDiagnosticOperation(task_environment=environment,
        phase_request=_external_request(Event()),
        run_candidate=lambda lease: AgentPhaseResult("owned-session", "attempt-1", AgentPhaseTerminationReason.COMPLETED),
        finish_candidate=lambda result, evidence: position._finish_candidate(request, result, evidence))
    position = _owned_position(operation)
    position._workspace = manager
    position._work_root = tmp_path / "work"
    result = LearningDiagnosticSupervisor().supervise(operation, absolute_timeout_seconds=10,
        no_progress_timeout_seconds=10, control_operation_timeout_seconds=1,
        stop_lifecycle_evidence_id="synthetic-candidate-snapshot-stop")
    assert operation._done.wait(1)
    assert type(result) is DiagnosticExecutionFailed
    assert type(operation.error) is DiagnosticCandidateEvidenceFailure
    assert result.failure_kind is DiagnosticExecutionFailureKind.CANDIDATE_SNAPSHOT
    assert result.candidate_snapshot_failure_reason is DiagnosticCandidateSnapshotFailureReason.PROTECTED_CANDIDATE_SURFACE_DIVERGED
    observed = _observe(position, operation, result)
    expected_hash = hashlib.sha256(b"candidate-surface-relative-path-v1\0" + sentinel.encode()).hexdigest()
    assert observed["operation"].get("candidate_surface_diagnostic") == {
        "branch": "pre_snapshot_scan", "relative_path_sha256": expected_hash, "entry_kind": "symlink"}
    exported = json.dumps(observed)
    assert sentinel not in exported and str(outside) not in exported
    assert not outside.exists()
    assert not (position._snapshot_root / "attempt-1").exists()
