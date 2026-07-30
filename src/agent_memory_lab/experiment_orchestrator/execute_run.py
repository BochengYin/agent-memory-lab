"""One admitted run executed only through its append-only raw seal."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from agent_memory_lab.authentication import OwnedSecretRegistryCapability
from agent_memory_lab.execution.container_image_admission import (
    TrustedContainerImageAdmission,
)
from agent_memory_lab.execution.environment_cleanup import (
    EnvironmentCleanupCommand,
    EnvironmentCleanupResult,
    execute_environment_cleanup_commands,
)
from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    DiagnosticRunPaused,
    DiagnosticRunRequest,
    RawDiagnosticRunResult,
    execute_raw_diagnostic_run,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalAgentRuntime,
    FormalEvaluatorCatalog,
    FormalExperimentAdmission,
)
from agent_memory_lab.feedback.sanitized_failure_feedback import (
    SanitizedFailureFeedbackProjector,
)
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironment
from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.models.benchmark import RepositoryScenario
from agent_memory_lab.models.candidate_evidence import CandidateEvidenceRetentionClass
from agent_memory_lab.models.execution import (
    AuthoritativeHookDescriptor,
    CodingTaskHookAuthorization,
)
from agent_memory_lab.models.experiment import ScheduledBenchmarkRun
from agent_memory_lab.models.experiment_execution import PauseSignal
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    FailedAt,
    IncidentActor,
    IncidentKind,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.run_records import (
    BenchmarkRunPauseEvidence,
    EmergencyEnvironmentCleanupAttemptEvidence,
    EmergencyEnvironmentCleanupEvidence,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PositionSealed,
)
from agent_memory_lab.models.tool_mediator import CodingTaskToolAuthorization
from agent_memory_lab.run_records.recorder import RunRecorder, RunRecordSecretFilteringError
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)


class FormalRunExecutionError(RuntimeError):
    """An admitted run cannot be resolved or composed without inference."""


@dataclass(frozen=True)
class FormalRunEnvironmentRequest:
    """Infrastructure inputs plus the only capability for registering runtime secrets.

    The environment factory must register each materialized credential and stable
    CodingTask gateway identity before exposing it to agent or record-producing code.
    Later rotations register additional values; registration never removes prior values.
    A factory that acquires a resource before returning must immediately register one
    idempotent emergency-cleanup callback so the orchestrator can unwind a failed
    factory or pre-position run preparation.  A successful raw run proves that normal
    ExecutionEnvironment cleanup took ownership, so emergency callbacks are dismissed.
    """

    scheduled_run: ScheduledBenchmarkRun
    scenario: RepositoryScenario
    agent_image: TrustedContainerImageAdmission
    evaluator_image: TrustedContainerImageAdmission | None
    run_root: Path
    register_run_record_secret_values: Callable[[tuple[str, ...]], None] = field(
        repr=False,
        compare=False,
    )
    register_environment_cleanup: Callable[[EnvironmentCleanupCommand], None] = field(
        repr=False,
        compare=False,
    )
    register_run_record_secret_owner: Callable[[tuple[memoryview, ...]], None] | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    run_record_secret_registry: OwnedSecretRegistryCapability | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    evaluator_catalog: FormalEvaluatorCatalog | None = None

    def __post_init__(self) -> None:
        if (self.evaluator_image is None) == (self.evaluator_catalog is None):
            raise ValueError("run request must declare exactly one evaluator or catalog")
        if not callable(self.register_run_record_secret_values):
            raise ValueError("register_run_record_secret_values must be callable")
        if not callable(self.register_environment_cleanup):
            raise ValueError("register_environment_cleanup must be callable")
        if self.register_run_record_secret_owner is not None and not callable(
            self.register_run_record_secret_owner
        ):
            raise ValueError("register_run_record_secret_owner must be callable or None")
        if (
            self.run_record_secret_registry is not None
            and type(self.run_record_secret_registry) is not OwnedSecretRegistryCapability
        ):
            raise ValueError(
                "run_record_secret_registry must be an OwnedSecretRegistryCapability or None"
            )


FormalRunEnvironmentFactory = Callable[[FormalRunEnvironmentRequest], ExecutionEnvironment]


@dataclass(frozen=True)
class RawFormalRunExecution:
    scheduled_run: ScheduledBenchmarkRun
    scenario: RepositoryScenario
    runtime: FormalAgentRuntime
    mechanism_id: str
    run_root: Path
    recorder: RunRecorder
    raw_execution: RawDiagnosticRunResult | None
    emergency_cleanup: EmergencyEnvironmentCleanupEvidence | None
    pause_evidence: BenchmarkRunPauseEvidence | None = None


class FormalRunPaused(FormalRunExecutionError):
    """A cooperative pause sealed neutral evidence without reducing a run outcome."""

    def __init__(
        self,
        *,
        run: RawFormalRunExecution,
        isolation_proven: bool,
    ) -> None:
        if type(run) is not RawFormalRunExecution or run.raw_execution is not None:
            raise TypeError("FormalRunPaused requires a raw-outcome-less formal run")
        if type(run.pause_evidence) is not BenchmarkRunPauseEvidence:
            raise TypeError("FormalRunPaused requires durable pause evidence")
        if type(isolation_proven) is not bool:
            raise TypeError("isolation_proven must be a bool")
        self.run = run
        self.evidence = run.pause_evidence
        self.isolation_proven = isolation_proven
        super().__init__("formal BenchmarkRun paused at a safe lifecycle seam")


class FormalRunAborted(FormalRunExecutionError):
    """A direct run failed after sealing an excluded pre-position RunAbort."""

    def __init__(
        self,
        message: str,
        *,
        run: RawFormalRunExecution,
        continuation_safe: bool,
    ) -> None:
        if type(run) is not RawFormalRunExecution or run.raw_execution is not None:
            raise TypeError("FormalRunAborted requires a raw-outcome-less formal run")
        if type(continuation_safe) is not bool:
            raise TypeError("continuation_safe must be a bool")
        self.run = run
        self.continuation_safe = continuation_safe
        super().__init__(message)


class FormalRunIsolationUnproven(FormalRunExecutionError):
    """A raw run sealed, but its environment isolation cannot authorize another run."""

    def __init__(self, *, run: RawFormalRunExecution) -> None:
        if type(run) is not RawFormalRunExecution or run.raw_execution is None:
            raise TypeError("FormalRunIsolationUnproven requires a sealed raw execution")
        if run.emergency_cleanup is None or run.emergency_cleanup.batch_continuation_safe:
            raise TypeError("FormalRunIsolationUnproven requires blocking cleanup evidence")
        self.run = run
        super().__init__("formal run environment isolation was not proven")


class FormalRunReachedAbort(FormalRunExecutionError):
    """A reached RunAbort sealed safely, but no later environment may execute."""

    def __init__(self, *, run: RawFormalRunExecution) -> None:
        if type(run) is not RawFormalRunExecution or run.raw_execution is not None:
            raise TypeError("FormalRunReachedAbort requires a raw-outcome-less formal run")
        if (
            run.emergency_cleanup is None
            or not run.emergency_cleanup.resource_cleanup_safe
            or run.emergency_cleanup.batch_continuation_safe
        ):
            raise TypeError(
                "FormalRunReachedAbort requires safe cleanup without continuation authority"
            )
        self.run = run
        super().__init__("formal reached RunAbort prevents later environment execution")


class _EnvironmentCleanupRegistry:
    """Own supervised LIFO cleanup across a fallible factory boundary."""

    def __init__(
        self,
        *,
        resolved_timeout_seconds: int,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._commands: list[EnvironmentCleanupCommand] = []
        self._result: EnvironmentCleanupResult | None = None
        self._resolved_timeout_seconds = resolved_timeout_seconds
        self._monotonic_clock = monotonic_clock

    def register(self, command: EnvironmentCleanupCommand) -> None:
        if type(command) is not EnvironmentCleanupCommand:
            raise _EnvironmentCleanupRegistrationError(
                "environment cleanup requires a serializable command descriptor"
            )
        if self._result is not None:
            raise FormalRunExecutionError("environment cleanup registration is already closed")
        if any(existing.cleanup_id == command.cleanup_id for existing in self._commands):
            raise _EnvironmentCleanupRegistrationError(
                "environment cleanup identities must be unique"
            )
        self._commands.append(command)

    def close(self) -> EnvironmentCleanupResult:
        if self._result is None:
            self._result = execute_environment_cleanup_commands(
                tuple(self._commands),
                resolved_timeout_seconds=self._resolved_timeout_seconds,
                monotonic_clock=self._monotonic_clock,
            )
        return self._result

    @property
    def registered_cleanup_ids(self) -> tuple[str, ...]:
        return tuple(command.cleanup_id for command in self._commands)

    def dismiss(self) -> None:
        if self._result is not None:
            raise FormalRunExecutionError("executed emergency cleanup cannot be dismissed")
        self._commands.clear()


class _EnvironmentCleanupRegistrationError(FormalRunExecutionError):
    """A factory attempted to register in-process or ambiguous cleanup work."""


def execute_run(
    *,
    admission: FormalExperimentAdmission,
    run_id: str,
    artifact_root: Path,
    execution_environment_factory: FormalRunEnvironmentFactory,
    recorder_clock: Callable[[], datetime] | None = None,
    monotonic_clock: Callable[[], float] = time.monotonic,
    pause_signal: PauseSignal | None = None,
) -> RawFormalRunExecution:
    """Execute one schedule member through raw seal or an excluded pre-position abort."""

    if type(admission) is not FormalExperimentAdmission:
        raise TypeError("admission must be a FormalExperimentAdmission")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("run_id must be a non-empty string")
    if not isinstance(artifact_root, Path):
        raise TypeError("artifact_root must be a Path")
    if not callable(execution_environment_factory):
        raise TypeError("execution_environment_factory must be callable")

    planned = admission.planned_experiment
    scheduled = tuple(run for run in planned.schedule.runs if run.run_id == run_id)
    if len(scheduled) != 1:
        raise FormalRunExecutionError(f"run_id is not an exact schedule member: {run_id}")
    scheduled_run = scheduled[0]
    runtime = _exact_runtime(admission, scheduled_run.coding_agent_id)
    scenario = _exact_scenario(admission, scheduled_run.scenario_id)
    variant = next(
        variant
        for variant in planned.plan.variants
        if variant.variant_id == scheduled_run.variant_id
    )
    mechanism_factory = next(
        factory
        for factory in admission.memory_mechanisms
        if factory.mechanism_id == variant.mechanism_id
    )
    formal_tool_authorizations = _task_tool_authorizations(
        admission,
        scheduled_run=scheduled_run,
        scenario=scenario,
    )
    formal_hook_authorizations = _task_hook_authorizations(
        admission,
        scheduled_run=scheduled_run,
        scenario=scenario,
    )

    run_root = artifact_root / "runs" / scheduled_run.run_id
    try:
        run_root.mkdir(parents=True, exist_ok=False)
    except FileExistsError as error:
        raise FormalRunExecutionError(
            f"run artifact root already exists: {scheduled_run.run_id}"
        ) from error
    run_record_secret_filter = RejectingExactValueRunRecordSecretFilter()
    recorder = RunRecorder(
        run_root / "records",
        clock=recorder_clock,
        secret_filter=run_record_secret_filter,
        candidate_evidence_retention=(CandidateEvidenceRetentionClass.FORMAL_INDEFINITE),
    )
    cleanup_registry = _EnvironmentCleanupRegistry(
        resolved_timeout_seconds=(
            planned.resolved_policies.phase_deadline_policy.environment_close_timeout_seconds
        ),
        monotonic_clock=monotonic_clock,
    )
    mechanism: MemoryMechanism | None = None
    environment: ExecutionEnvironment | None = None
    raw_execution: RawDiagnosticRunResult | None = None
    cleanup_result: EnvironmentCleanupResult | None = None
    registered_cleanup_ids: tuple[str, ...] = ()
    environment_isolation_proven = False
    failure: BaseException | None = None
    failure_boundary = "mechanism construction"
    try:
        mechanism = mechanism_factory.create()
        if not isinstance(mechanism, MemoryMechanism):
            raise FormalRunExecutionError("admitted mechanism factory returned an invalid value")
        if getattr(mechanism, "mechanism_id", None) != variant.mechanism_id:
            raise FormalRunExecutionError("admitted mechanism factory changed identity")
        failure_boundary = "environment preparation"
        environment = execution_environment_factory(
            FormalRunEnvironmentRequest(
                scheduled_run=scheduled_run,
                scenario=scenario,
                agent_image=runtime.image,
                evaluator_image=admission.evaluator_image,
                evaluator_catalog=admission.evaluator_catalog,
                run_root=run_root,
                register_run_record_secret_values=(run_record_secret_filter.register_secret_values),
                register_environment_cleanup=cleanup_registry.register,
                register_run_record_secret_owner=(
                    run_record_secret_filter.register_owned_secret_values
                ),
                run_record_secret_registry=(
                    run_record_secret_filter.credential_secret_registry_capability()
                ),
            )
        )
        if not isinstance(environment, ExecutionEnvironment):
            raise FormalRunExecutionError(
                "execution_environment_factory must return an ExecutionEnvironment"
            )
        failure_boundary = "run preparation"
        raw_execution = execute_raw_diagnostic_run(
            DiagnosticRunRequest(
                benchmark_run_id=scheduled_run.run_id,
                scenario=scenario,
                task_position=None,
                work_root=run_root / "work",
                policies=planned.resolved_policies,
                agent=runtime.agent,
                memory_mechanism=mechanism,
                execution_environment=environment,
                feedback_projector=SanitizedFailureFeedbackProjector(),
                recorder=recorder,
                monotonic_clock=monotonic_clock,
                verified_tool_artifacts=runtime.verified_tool_artifacts,
                formal_tool_authorizations=formal_tool_authorizations,
                formal_hook_authorizations=formal_hook_authorizations,
                pause_signal=pause_signal,
            )
        )
        if type(raw_execution.raw_benchmark_run_outcome) is FailedAt and pause_signal is not None:
            publish_pause = getattr(pause_signal, "set", None)
            if not callable(publish_pause):
                raise TypeError("FailedAt pause_signal must expose callable set()")
            # Publish before run-level isolation validation returns to the lane
            # worker, closing the parent-dispatch window at this composition seam.
            publish_pause()
    except BaseException as error:
        failure = error
    finally:
        registered_cleanup_ids = cleanup_registry.registered_cleanup_ids
        environment_isolation_proven = (
            (failure is None and raw_execution is not None)
            or (isinstance(failure, DiagnosticRunPaused) and failure.evidence.isolation_proven)
        ) and _environment_isolation_is_proven(recorder)
        if environment_isolation_proven:
            cleanup_registry.dismiss()
        else:
            cleanup_result = cleanup_registry.close()

    can_seal_unreached_abort = (
        failure is not None
        and not isinstance(failure, DiagnosticRunPaused)
        and _requires_unreached_infrastructure_abort(recorder, failure)
    )
    cleanup_evidence: EmergencyEnvironmentCleanupEvidence | None = None
    if cleanup_result is not None:
        cleanup_evidence = _durable_cleanup_evidence(
            run_id=scheduled_run.run_id,
            registered_cleanup_ids=registered_cleanup_ids,
            result=cleanup_result,
            batch_continuation_safe=(
                can_seal_unreached_abort
                and cleanup_result.continuation_safe
                and isinstance(failure, Exception)
                and not isinstance(failure, _EnvironmentCleanupRegistrationError)
            ),
        )
        if recorder.persistence_intact:
            recorder.record_emergency_environment_cleanup(cleanup_evidence)

    if failure is not None:
        if isinstance(failure, DiagnosticRunPaused):
            paused_run = RawFormalRunExecution(
                scheduled_run=scheduled_run,
                scenario=scenario,
                runtime=runtime,
                mechanism_id=variant.mechanism_id,
                run_root=run_root,
                recorder=recorder,
                raw_execution=None,
                emergency_cleanup=cleanup_evidence,
                pause_evidence=failure.evidence,
            )
            isolation_proven = failure.evidence.isolation_proven and (
                environment_isolation_proven
                or (cleanup_evidence is not None and cleanup_evidence.resource_cleanup_safe)
            )
            raise FormalRunPaused(
                run=paused_run,
                isolation_proven=isolation_proven,
            ) from None
        if can_seal_unreached_abort:
            _record_unreached_infrastructure_abort(
                recorder=recorder,
                run_id=scheduled_run.run_id,
                task_position=scenario.coding_tasks[0].position,
                failure_boundary=failure_boundary,
                cleanup_succeeded=(
                    cleanup_evidence is not None and cleanup_evidence.resource_cleanup_safe
                ),
            )
        if _has_sealed_unreached_abort(recorder):
            if cleanup_evidence is None:
                raise FormalRunExecutionError(
                    "unreached abort is missing durable emergency cleanup evidence"
                ) from None
            raise FormalRunAborted(
                f"formal {failure_boundary} failed",
                run=RawFormalRunExecution(
                    scheduled_run=scheduled_run,
                    scenario=scenario,
                    runtime=runtime,
                    mechanism_id=variant.mechanism_id,
                    run_root=run_root,
                    recorder=recorder,
                    raw_execution=None,
                    emergency_cleanup=cleanup_evidence,
                ),
                continuation_safe=cleanup_evidence.batch_continuation_safe,
            ) from None
        if _has_sealed_reached_abort(recorder):
            reached_run = RawFormalRunExecution(
                scheduled_run=scheduled_run,
                scenario=scenario,
                runtime=runtime,
                mechanism_id=variant.mechanism_id,
                run_root=run_root,
                recorder=recorder,
                raw_execution=None,
                emergency_cleanup=cleanup_evidence,
            )
            if cleanup_evidence is not None and cleanup_evidence.resource_cleanup_safe:
                raise FormalRunReachedAbort(run=reached_run) from None
            raise FormalRunAborted(
                f"formal {failure_boundary} failed after reaching a CodingTask",
                run=reached_run,
                continuation_safe=False,
            ) from None
        raise failure
    if raw_execution is None or environment is None or mechanism is None:
        raise FormalRunExecutionError("formal run did not produce raw execution evidence")
    formal_run = RawFormalRunExecution(
        scheduled_run=scheduled_run,
        scenario=scenario,
        runtime=runtime,
        mechanism_id=variant.mechanism_id,
        run_root=run_root,
        recorder=recorder,
        raw_execution=raw_execution,
        emergency_cleanup=cleanup_evidence,
    )
    if not environment_isolation_proven:
        raise FormalRunIsolationUnproven(run=formal_run)
    return formal_run


def _environment_isolation_is_proven(recorder: RunRecorder) -> bool:
    reached_positions = recorder.reached_positions
    if not reached_positions:
        return False
    sealed_positions = tuple(
        envelope.payload.task_position
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, PositionSealed)
    )
    close_evidence = tuple(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, EnvironmentCloseEvidence)
    )
    return (
        sealed_positions == reached_positions
        and tuple(evidence.task_position for evidence in close_evidence) == reached_positions
        and all(
            evidence.resource_disposition
            in {
                EnvironmentResourceDisposition.NOT_CREATED,
                EnvironmentResourceDisposition.DESTROYED,
            }
            for evidence in close_evidence
        )
    )


def _durable_cleanup_evidence(
    *,
    run_id: str,
    registered_cleanup_ids: tuple[str, ...],
    result: EnvironmentCleanupResult,
    batch_continuation_safe: bool,
) -> EmergencyEnvironmentCleanupEvidence:
    return EmergencyEnvironmentCleanupEvidence(
        evidence_id=f"{run_id}:emergency-environment-cleanup",
        resolved_timeout_seconds=result.resolved_timeout_seconds,
        started_monotonic=result.started_monotonic,
        deadline_monotonic=result.deadline_monotonic,
        ended_monotonic=result.ended_monotonic,
        registered_cleanup_ids=registered_cleanup_ids,
        attempts=tuple(
            EmergencyEnvironmentCleanupAttemptEvidence(
                cleanup_id=attempt.cleanup_id,
                resource_absent=attempt.resource_absent,
                termination_requested=attempt.termination_requested,
                process_reaped=attempt.process_reaped,
                streams_drained=attempt.streams_drained,
                process_group_quiescent=attempt.process_group_quiescent,
                failure_kind=attempt.failure_kind,
            )
            for attempt in result.attempts
        ),
        clock_integrity=result.clock_integrity,
        resource_cleanup_safe=result.continuation_safe,
        batch_continuation_safe=batch_continuation_safe,
    )


def _requires_unreached_infrastructure_abort(
    recorder: RunRecorder,
    failure: BaseException,
) -> bool:
    if (
        isinstance(failure, RunRecordSecretFilteringError)
        or not recorder.persistence_intact
        or recorder.reached_positions
    ):
        return False
    return not any(isinstance(envelope.payload, RunAbort) for envelope in recorder.envelopes)


def _has_sealed_unreached_abort(recorder: RunRecorder) -> bool:
    aborts = tuple(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, RunAbort)
    )
    dispositions = tuple(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunDisposition)
    )
    return (
        len(aborts) == 1
        and aborts[0].reached_task_position is None
        and not recorder.reached_positions
        and len(dispositions) == 1
        and dispositions[0] is not BenchmarkRunDisposition.SCORED
    )


def _has_sealed_reached_abort(recorder: RunRecorder) -> bool:
    aborts = tuple(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, RunAbort)
    )
    dispositions = tuple(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunDisposition)
    )
    return (
        len(aborts) == 1
        and aborts[0].reached_task_position is not None
        and bool(recorder.reached_positions)
        and len(dispositions) == 1
        and dispositions[0] is not BenchmarkRunDisposition.SCORED
    )


def _record_unreached_infrastructure_abort(
    *,
    recorder: RunRecorder,
    run_id: str,
    task_position: int,
    failure_boundary: str,
    cleanup_succeeded: bool,
) -> None:
    cleanup_clause = (
        "registered resources were cleaned"
        if cleanup_succeeded
        else "registered resource cleanup was not proven"
    )
    incident = BenchmarkRunIncident(
        incident_id=f"{run_id}:task-{task_position}:formal-run-preparation:infrastructure",
        kind=IncidentKind.INFRASTRUCTURE,
        reason=f"formal {failure_boundary} failed; {cleanup_clause}",
        actor=IncidentActor.INFRASTRUCTURE,
        earliest_affected_task_position=task_position,
        evidence_integrity=False,
    )
    abort = RunAbort(
        phase=RunPhase.WORKSPACE_PREPARE,
        target_task_position=task_position,
        reached_task_position=None,
        partial_state=RunPartialState.NOT_STARTED,
        evidence_integrity=False,
    )
    recorder.record_unreached_abort(incident=incident, abort=abort)
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)


def _task_tool_authorizations(
    admission: FormalExperimentAdmission,
    *,
    scheduled_run: ScheduledBenchmarkRun,
    scenario: RepositoryScenario,
) -> tuple[CodingTaskToolAuthorization, ...]:
    declarations = tuple(
        declaration
        for declaration in admission.runtime_declaration.tool_mediators
        if declaration.run_id == scheduled_run.run_id
    )
    task_ids = {task.coding_task_id for task in scenario.coding_tasks}
    if any(declaration.coding_task_id not in task_ids for declaration in declarations):
        raise FormalRunExecutionError(
            "formal tool mediator declaration targets a CodingTask outside its scenario"
        )
    return tuple(
        CodingTaskToolAuthorization(
            coding_task_id=task.coding_task_id,
            descriptors=tuple(
                sorted(
                    (
                        declaration.descriptor
                        for declaration in declarations
                        if declaration.coding_task_id == task.coding_task_id
                    ),
                    key=lambda descriptor: descriptor.contribution_id,
                )
            ),
        )
        for task in scenario.coding_tasks
    )


def _task_hook_authorizations(
    admission: FormalExperimentAdmission,
    *,
    scheduled_run: ScheduledBenchmarkRun,
    scenario: RepositoryScenario,
) -> tuple[CodingTaskHookAuthorization, ...]:
    declarations = tuple(
        declaration
        for declaration in admission.runtime_declaration.hook_dispatches
        if declaration.run_id == scheduled_run.run_id
    )
    task_ids = {task.coding_task_id for task in scenario.coding_tasks}
    if any(declaration.coding_task_id not in task_ids for declaration in declarations):
        raise FormalRunExecutionError(
            "formal hook dispatch declaration targets a CodingTask outside its scenario"
        )
    return tuple(
        CodingTaskHookAuthorization(
            coding_task_id=task.coding_task_id,
            descriptors=tuple(
                sorted(
                    (
                        AuthoritativeHookDescriptor(
                            contribution_id=declaration.contribution_id,
                            provider_id=declaration.resolved_hook.dispatch_policy.provider_id,
                            resolved_hook=declaration.resolved_hook,
                        )
                        for declaration in declarations
                        if declaration.coding_task_id == task.coding_task_id
                    ),
                    key=lambda descriptor: descriptor.identity,
                )
            ),
        )
        for task in scenario.coding_tasks
    )


def _exact_runtime(
    admission: FormalExperimentAdmission,
    coding_agent_id: str,
) -> FormalAgentRuntime:
    matches = tuple(
        runtime for runtime in admission.agents if runtime.coding_agent_id == coding_agent_id
    )
    if len(matches) != 1:
        raise FormalRunExecutionError(
            f"admission does not contain one exact CodingAgent runtime: {coding_agent_id}"
        )
    return matches[0]


def _exact_scenario(
    admission: FormalExperimentAdmission,
    scenario_id: str,
) -> RepositoryScenario:
    matches = tuple(
        scenario
        for scenario in admission.planned_experiment.expanded_suite.repository_scenarios
        if scenario.scenario_id == scenario_id
    )
    if len(matches) != 1:
        raise FormalRunExecutionError(
            f"admission does not contain one exact RepositoryScenario: {scenario_id}"
        )
    return matches[0]
