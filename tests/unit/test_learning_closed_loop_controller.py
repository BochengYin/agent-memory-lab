from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator.learning_closed_loop_authorization import (
    build_learning_closed_loop_authorization,
    encode_learning_closed_loop_authorization,
)
from agent_memory_lab.experiment_orchestrator.learning_closed_loop_controller import (
    LearningClosedLoopEvent,
    LearningClosedLoopJournal,
    LearningClosedLoopStage,
)
from agent_memory_lab.experiment_orchestrator.learning_production_dispatcher import (
    LearningProductionDispatchResult,
    LearningProductionRunPublicState,
)
from agent_memory_lab.metrics.learning_scoring import summarize_learning_experiment
from agent_memory_lab.models.learning_execution import LearningPartialReason
from tests.integration.test_learning_production_dispatcher import _finished
from tests.unit.test_learning_production_admission import _admitted_manifest
from tests.unit.test_learning_status_wire import _partial_result


NOW = datetime(2026, 8, 27, 1, 0, tzinfo=UTC)


def _authorization() -> tuple[bytes, str]:
    encoded = encode_learning_closed_loop_authorization(
        build_learning_closed_loop_authorization(
            _admitted_manifest(),
            authorization_id="learning-v1-closed-loop-controller-test",
        )
    )
    return encoded, hashlib.sha256(encoded).hexdigest()


def _event(
    ordinal: int,
    cycle: int,
    stage: LearningClosedLoopStage,
    *,
    manifest_sha256: str | None = None,
    finished: int = 0,
    partial: int = 0,
    not_started: int = 2,
) -> LearningClosedLoopEvent:
    return LearningClosedLoopEvent(
        schema_version=1,
        event_ordinal=ordinal,
        cycle_ordinal=cycle,
        stage=stage,
        observed_at_utc=NOW + timedelta(seconds=ordinal),
        production_manifest_sha256=manifest_sha256,
        planned_run_count=2,
        started_run_count=finished + partial,
        finished_run_count=finished,
        partial_run_count=partial,
        not_started_run_count=not_started,
        typed_stop_reasons=(),
        formal_score_allowed=False,
    )


def test_closed_loop_journal_rejects_missing_outer_grant_before_writing(
    tmp_path: Path,
) -> None:
    authorization_bytes, _authorization_sha256 = _authorization()
    root = tmp_path / "closed-loop"

    with pytest.raises(ValueError, match="closed-loop authorization is absent"):
        LearningClosedLoopJournal.initialize(
            root=root,
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256="0" * 64,
            observed_at_utc=NOW,
        )

    assert not root.exists()


def test_closed_loop_journal_is_canonical_append_only_and_restartable(
    tmp_path: Path,
) -> None:
    authorization_bytes, authorization_sha256 = _authorization()
    root = tmp_path / "closed-loop"
    journal = LearningClosedLoopJournal.initialize(
        root=root,
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
        observed_at_utc=NOW,
    )
    assert journal.events[0].stage is LearningClosedLoopStage.AUTHORIZATION_VERIFIED

    journal.append(_event(2, 1, LearningClosedLoopStage.PROBES_STARTED))
    journal.append(_event(3, 1, LearningClosedLoopStage.PROBES_COMPLETED))
    manifest_sha256 = "a" * 64
    journal.append(
        _event(
            4,
            1,
            LearningClosedLoopStage.MANIFEST_ADMITTED,
            manifest_sha256=manifest_sha256,
        )
    )
    journal.append(
        _event(
            5,
            1,
            LearningClosedLoopStage.DISPATCH_STARTED,
            manifest_sha256=manifest_sha256,
        )
    )
    journal.append(
        _event(
            6,
            1,
            LearningClosedLoopStage.DISPATCH_COMPLETED,
            manifest_sha256=manifest_sha256,
            finished=1,
            partial=1,
            not_started=0,
        )
    )
    journal.append(
        LearningClosedLoopEvent(
            **{
                **_event(
                    7,
                    1,
                    LearningClosedLoopStage.REPAIR_REQUIRED,
                    manifest_sha256=manifest_sha256,
                    finished=1,
                    partial=1,
                    not_started=0,
                ).__dict__,
                "typed_stop_reasons": ("diagnostic_no_progress_stopped",),
            }
        )
    )

    reopened = LearningClosedLoopJournal.open(
        root=root,
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
    )
    assert reopened.events == journal.events
    assert [path.name for path in sorted((root / "events").iterdir())] == [
        f"{ordinal:06d}.json" for ordinal in range(1, 8)
    ]


def test_closed_loop_journal_rejects_transition_skip_and_manifest_drift(
    tmp_path: Path,
) -> None:
    authorization_bytes, authorization_sha256 = _authorization()
    journal = LearningClosedLoopJournal.initialize(
        root=tmp_path / "closed-loop",
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
        observed_at_utc=NOW,
    )

    with pytest.raises(ValueError, match="closed-loop stage transition"):
        journal.append(
            _event(
                2,
                1,
                LearningClosedLoopStage.DISPATCH_STARTED,
                manifest_sha256="a" * 64,
            )
        )

    journal.append(_event(2, 1, LearningClosedLoopStage.PROBES_STARTED))
    journal.append(_event(3, 1, LearningClosedLoopStage.PROBES_COMPLETED))
    journal.append(
        _event(
            4,
            1,
            LearningClosedLoopStage.MANIFEST_ADMITTED,
            manifest_sha256="a" * 64,
        )
    )
    with pytest.raises(ValueError, match="manifest changed within one cycle"):
        journal.append(
            _event(
                5,
                1,
                LearningClosedLoopStage.DISPATCH_STARTED,
                manifest_sha256="b" * 64,
            )
        )


def test_closed_loop_journal_seals_terminal_completion(
    tmp_path: Path,
) -> None:
    authorization_bytes, authorization_sha256 = _authorization()
    journal = LearningClosedLoopJournal.initialize(
        root=tmp_path / "closed-loop",
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
        observed_at_utc=NOW,
    )
    manifest_sha256 = "a" * 64
    journal.append(_event(2, 1, LearningClosedLoopStage.PROBES_STARTED))
    journal.append(_event(3, 1, LearningClosedLoopStage.PROBES_COMPLETED))
    journal.append(
        _event(
            4,
            1,
            LearningClosedLoopStage.MANIFEST_ADMITTED,
            manifest_sha256=manifest_sha256,
        )
    )
    journal.append(
        _event(
            5,
            1,
            LearningClosedLoopStage.DISPATCH_STARTED,
            manifest_sha256=manifest_sha256,
        )
    )
    journal.append(
        _event(
            6,
            1,
            LearningClosedLoopStage.DISPATCH_COMPLETED,
            manifest_sha256=manifest_sha256,
            finished=2,
            partial=0,
            not_started=0,
        )
    )
    journal.append(
        _event(
            7,
            1,
            LearningClosedLoopStage.EXPERIMENT_COMPLETED,
            manifest_sha256=manifest_sha256,
            finished=2,
            partial=0,
            not_started=0,
        )
    )

    with pytest.raises(ValueError, match="already terminal"):
        journal.append(_event(8, 2, LearningClosedLoopStage.PROBES_STARTED))


def test_closed_loop_journal_records_exact_dispatch_result_cover(
    tmp_path: Path,
) -> None:
    authorization_bytes, authorization_sha256 = _authorization()
    manifest = _admitted_manifest()
    journal = LearningClosedLoopJournal.initialize(
        root=tmp_path / "closed-loop",
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
        observed_at_utc=NOW,
    )
    journal.begin_probes(observed_at_utc=NOW + timedelta(seconds=1))
    journal.complete_probes(observed_at_utc=NOW + timedelta(seconds=2))
    manifest_sha256 = "a" * 64
    journal.admit_manifest(
        production_manifest_sha256=manifest_sha256,
        observed_at_utc=NOW + timedelta(seconds=3),
    )
    journal.begin_dispatch(observed_at_utc=NOW + timedelta(seconds=4))
    results = tuple(_finished(plan) for plan in manifest.protocol_manifest.runs)
    states = tuple(
        LearningProductionRunPublicState(
            run_id=plan.run_id,
            planned_ordinal=plan.planned_ordinal,
            lane_id=f"lane-{plan.planned_ordinal}",
            planned=True,
            started=True,
            completed=True,
            partial=False,
            not_started=False,
            completed_position_count=len(plan.positions),
            solved_position_count=len(plan.positions),
            unsolved_position_count=0,
            typed_failure_reason=None,
            observability=None,
            result_seal=None,
        )
        for plan in manifest.protocol_manifest.runs
    )
    dispatch = LearningProductionDispatchResult(
        production_manifest_sha256=manifest_sha256,
        artifact_root=tmp_path / "dispatch",
        results=results,
        states=states,
        failures=(),
        report=summarize_learning_experiment(manifest.protocol_manifest, results),
    )

    terminal = journal.complete_dispatch(
        result=dispatch,
        observed_at_utc=NOW + timedelta(seconds=5),
    )

    assert terminal.stage is LearningClosedLoopStage.EXPERIMENT_COMPLETED
    assert terminal.finished_run_count == 2
    assert terminal.formal_score_allowed is False


def test_closed_loop_journal_retries_typed_probe_failure_without_manifest(
    tmp_path: Path,
) -> None:
    authorization_bytes, authorization_sha256 = _authorization()
    journal = LearningClosedLoopJournal.initialize(
        root=tmp_path / "closed-loop",
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
        observed_at_utc=NOW,
    )
    journal.begin_probes(observed_at_utc=NOW + timedelta(seconds=1))

    repair = journal.require_repair(
        typed_stop_reasons=("probe:close",),
        observed_at_utc=NOW + timedelta(seconds=2),
    )
    retry = journal.begin_probes(observed_at_utc=NOW + timedelta(seconds=3))

    assert repair.production_manifest_sha256 is None
    assert repair.typed_stop_reasons == ("probe:close",)
    assert retry.cycle_ordinal == 2


def test_closed_loop_journal_reopen_rejects_symlinked_event_before_read(
    tmp_path: Path,
) -> None:
    authorization_bytes, authorization_sha256 = _authorization()
    root = tmp_path / "closed-loop"
    LearningClosedLoopJournal.initialize(
        root=root,
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
        observed_at_utc=NOW,
    )
    event_path = root / "events/000001.json"
    retained = event_path.read_bytes()
    event_path.unlink()
    target = tmp_path / "outside-event.json"
    target.write_bytes(retained)
    event_path.symlink_to(target)

    with pytest.raises(ValueError, match="event path sequence drifted"):
        LearningClosedLoopJournal.open(
            root=root,
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256=authorization_sha256,
        )


def test_closed_loop_journal_projects_partial_reason_and_continues_to_repair(
    tmp_path: Path,
) -> None:
    authorization_bytes, authorization_sha256 = _authorization()
    manifest = _admitted_manifest()
    journal = LearningClosedLoopJournal.initialize(
        root=tmp_path / "closed-loop",
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
        observed_at_utc=NOW,
    )
    journal.begin_probes(observed_at_utc=NOW + timedelta(seconds=1))
    journal.complete_probes(observed_at_utc=NOW + timedelta(seconds=2))
    manifest_sha256 = "a" * 64
    journal.admit_manifest(
        production_manifest_sha256=manifest_sha256,
        observed_at_utc=NOW + timedelta(seconds=3),
    )
    journal.begin_dispatch(observed_at_utc=NOW + timedelta(seconds=4))
    plan = manifest.protocol_manifest.runs[0]
    partial_result = _partial_result(
        plan,
        active_task_position=1,
        active_candidate_tree_sha256="b" * 64,
    )
    states = (
        LearningProductionRunPublicState(
            run_id=plan.run_id,
            planned_ordinal=1,
            lane_id="lane-1",
            planned=True,
            started=True,
            completed=False,
            partial=True,
            not_started=False,
            completed_position_count=0,
            solved_position_count=0,
            unsolved_position_count=0,
            typed_failure_reason=LearningPartialReason.EXECUTION_INTERRUPTED,
            observability=None,
            result_seal=None,
        ),
        LearningProductionRunPublicState(
            run_id=manifest.protocol_manifest.runs[1].run_id,
            planned_ordinal=2,
            lane_id="lane-2",
            planned=True,
            started=False,
            completed=False,
            partial=False,
            not_started=True,
            completed_position_count=0,
            solved_position_count=0,
            unsolved_position_count=0,
            typed_failure_reason=None,
            observability=None,
            result_seal=None,
        ),
    )
    dispatch = LearningProductionDispatchResult(
        production_manifest_sha256=manifest_sha256,
        artifact_root=tmp_path / "dispatch",
        results=(partial_result,),
        states=states,
        failures=(),
        report=None,
    )

    terminal = journal.complete_dispatch(
        result=dispatch,
        observed_at_utc=NOW + timedelta(seconds=5),
    )

    assert terminal.stage is LearningClosedLoopStage.REPAIR_REQUIRED
    assert terminal.typed_stop_reasons == ("execution_interrupted",)
    assert terminal.partial_run_count == 1
    assert terminal.not_started_run_count == 1
