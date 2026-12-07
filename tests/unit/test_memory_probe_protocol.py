from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import (
    ProbeCellResult,
    ProbeEpisode,
    ProbePlan,
    ProbeTask,
    build_probe_report,
    build_probe_schedule,
    dump_probe_plan,
    load_probe_plan,
    probe_cell_result_from_dict,
    probe_cell_result_to_dict,
    probe_plan_from_dict,
    probe_plan_to_dict,
    seal_probe_plan,
)


def plan(**changes) -> ProbePlan:
    first = ProbeEpisode(
        "episode-1", ProbeTask("repo-a", "source-1"), ProbeTask("repo-a", "target-1"),
        memory_source_episode_id="episode-2",
    )
    second = ProbeEpisode(
        "episode-2", ProbeTask("repo-b", "source-2"), ProbeTask("repo-b", "target-2"),
        relation="counterexample", memory_source_episode_id="episode-1",
    )
    return replace(ProbePlan("probe-test", (first, second), seed=42), **changes)


def result_for(
    probe_plan: ProbePlan, episode: str, arm: str, *,
    target: bool | None = True, regression: bool | None = True,
    status: str = "completed", repetition: int = 1, **changes,
) -> ProbeCellResult:
    cell = next(cell for cell in build_probe_schedule(probe_plan)
                if (cell.episode_id, cell.arm, cell.repetition) == (episode, arm, repetition))
    return ProbeCellResult(
        cell.cell_id, cell.episode_id, cell.arm, cell.repetition,
        status, target, regression, 2.5, **changes,
    )


def test_plan_round_trip_is_canonical_and_commits_every_budget(tmp_path) -> None:
    original = plan()
    path = tmp_path / "plan.json"
    dump_probe_plan(original, path)
    assert load_probe_plan(path) == original
    assert probe_plan_from_dict(probe_plan_to_dict(original)) == original
    encoded = path.read_text()
    dump_probe_plan(load_probe_plan(path), path)
    assert path.read_text() == encoded
    assert encoded == json.dumps(
        probe_plan_to_dict(original), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ) + "\n"
    for field, changed in (
        ("seed", 10), ("writer_effort", "medium"), ("reader_effort", "medium"),
        ("source_max_attempts", 1), ("source_timeout_seconds", 5),
        ("reader_timeout_seconds", 5), ("capture_timeout_seconds", 5),
        ("evaluation_timeout_seconds", 5), ("total_wall_seconds", 500),
        ("max_memory_chars", 500),
    ):
        assert seal_probe_plan(replace(original, **{field: changed})) != seal_probe_plan(original)


@pytest.mark.parametrize("mutation", ["seal", "budget", "extra", "missing", "schema"])
def test_decoder_rejects_modified_or_incompatible_plan(mutation) -> None:
    payload = probe_plan_to_dict(plan())
    if mutation == "seal":
        payload["seal"] = "0" * 64
    elif mutation == "budget":
        payload["plan"]["reader_timeout_seconds"] = 600
    elif mutation == "extra":
        payload["plan"]["allow_hidden_answers"] = True
    elif mutation == "missing":
        del payload["plan"]["source_effort"]
    else:
        payload["schema_version"] = "learning-v1"
    with pytest.raises(ValueError):
        probe_plan_from_dict(payload)


def test_json_reader_rejects_duplicate_keys_and_nonfinite_values(tmp_path) -> None:
    path = tmp_path / "plan.json"
    valid = json.dumps(probe_plan_to_dict(plan()))
    path.write_text(valid[:-1] + ', "seal": "duplicate"}')
    with pytest.raises(ValueError, match="duplicate"):
        load_probe_plan(path)
    path.write_text(valid.replace('"seed": 42', '"seed": NaN'))
    with pytest.raises(ValueError, match="non-finite"):
        load_probe_plan(path)


@pytest.mark.parametrize("changes", [
    {"episodes": []}, {"arms": ["none"]}, {"arms": ("none", "none")},
    {"arms": ("automatic",)}, {"repetitions": True}, {"seed": -1},
    {"reader_timeout_seconds": 1.5}, {"total_wall_seconds": 0},
    {"max_memory_chars": 0}, {"reader_effort": "minimum"},
    {"agent_id": "reference-solution"},
])
def test_plan_rejects_invalid_types_and_configuration(changes) -> None:
    with pytest.raises(ValueError):
        plan(**changes)


def test_plan_requires_explicit_mismatch_and_disallows_source_or_target_leakage() -> None:
    original = plan()
    first, second = original.episodes
    no_mismatch = replace(first, memory_source_episode_id=None)
    with pytest.raises(ValueError, match="explicit"):
        replace(original, episodes=(no_mismatch, second))
    assert replace(original, episodes=(no_mismatch,), arms=("none", "matched"))
    with pytest.raises(ValueError, match="declared episode"):
        replace(original, episodes=(replace(first, memory_source_episode_id="missing"), second))
    for source in (first.source, first.target):
        with pytest.raises(ValueError, match="mismatched source"):
            replace(original, episodes=(first, replace(second, source=source)))
    with pytest.raises(ValueError, match="different episode"):
        replace(first, memory_source_episode_id=first.episode_id)
    with pytest.raises(ValueError, match="different tasks"):
        replace(first, target=first.source)


def test_schedule_is_seeded_balanced_interleaved_and_has_stable_identities() -> None:
    original = plan(repetitions=4)
    schedule = build_probe_schedule(original)
    assert schedule == build_probe_schedule(original)
    assert len(schedule) == len({cell.cell_id for cell in schedule}) == 24
    positions = Counter()
    blocks = set()
    for index in range(0, len(schedule), 3):
        block = schedule[index:index + 3]
        assert len({(cell.episode_id, cell.repetition) for cell in block}) == 1
        assert {cell.arm for cell in block} == set(original.arms)
        blocks.add((block[0].episode_id, block[0].repetition))
        positions.update((cell.arm, position) for position, cell in enumerate(block))
    assert len(blocks) == 8
    for arm in original.arms:
        counts = [positions[arm, index] for index in range(3)]
        assert max(counts) - min(counts) <= 1
    changed = build_probe_schedule(replace(original, seed=43))
    assert {cell.cell_id for cell in schedule}.isdisjoint(cell.cell_id for cell in changed)
    assert [(cell.episode_id, cell.arm, cell.repetition) for cell in schedule] != [
        (cell.episode_id, cell.arm, cell.repetition) for cell in changed
    ]


def test_result_codec_preserves_exposure_without_claiming_application() -> None:
    original = plan()
    result = result_for(
        original, "episode-1", "matched", selected_memory_ids=("memory-1", "memory-2"),
        exposed_memory_ids=("memory-1",),
    )
    assert probe_cell_result_from_dict(probe_cell_result_to_dict(result)) == result
    report = build_probe_report(original, [result])
    assert report["per_arm"]["matched"]["memory_exposed_cells"] == 1
    assert "Application remains unknown" in report["interpretation"]["memory_exposure"]
    assert "memory_applied" not in json.dumps(report)


@pytest.mark.parametrize("changes", [
    {"elapsed_seconds": float("nan")}, {"elapsed_seconds": -1},
    {"elapsed_seconds": True}, {"target_pass": 1}, {"regression_pass": None},
    {"status": "timeout"}, {"failure_reason": "Oops /private/token"},
    {"failure_reason": "model_timeout"}, {"selected_memory_ids": ["id"]},
    {"selected_memory_ids": ("same", "same")}, {"exposed_memory_ids": ("unselected",)},
])
def test_result_rejects_inconsistent_outcomes_and_unsafe_evidence(changes) -> None:
    result = result_for(plan(), "episode-1", "matched")
    with pytest.raises(ValueError):
        replace(result, **changes)


def test_none_arm_cannot_carry_memory() -> None:
    with pytest.raises(ValueError, match="none arm"):
        result_for(plan(), "episode-1", "none", selected_memory_ids=("memory-1",))


def test_report_keeps_missing_and_infrastructure_failures_in_assigned_denominator() -> None:
    original = plan()
    results = [
        result_for(original, "episode-1", "none"),
        result_for(original, "episode-1", "matched", regression=False),
        result_for(original, "episode-1", "mismatched", target=None, regression=None,
                   status="timeout", failure_reason="reader_timeout"),
        result_for(original, "episode-2", "none", target=False),
        result_for(original, "episode-2", "matched"),
    ]
    report = build_probe_report(original, results)
    assert report["assigned_cells"] == 6
    assert report["recorded_cells"] == 5
    assert len(report["cells"]) == 6
    matched = report["per_arm"]["matched"]
    assert matched["evaluable"] == matched["assigned"] == 2
    assert matched["safe_success"]["rate_all_assigned"] == 0.5
    assert matched["patch_regression"]["count"] == 1
    mismatch = report["per_arm"]["mismatched"]
    assert mismatch["coverage"] == 0
    assert mismatch["status_counts"]["timeout"] == 1
    assert mismatch["status_counts"]["not_started"] == 1
    assert mismatch["safe_success"]["rate_all_assigned"] == 0
    assert mismatch["safe_success"]["rate_evaluable"] is None
    assert report["paired_vs_none"]["matched"]["gains"] == 1
    assert report["paired_vs_none"]["matched"]["losses"] == 1
    assert report["paired_vs_none"]["mismatched"]["evaluable_pairs"] == 0
    assert report["paired_vs_none"]["mismatched"]["losses"] == 0
    assert report["paired_vs_none"]["mismatched"]["loss_rate_evaluable_pairs"] is None


def test_report_requires_both_test_sets_and_both_pair_members() -> None:
    original = plan()
    results = [
        result_for(original, "episode-1", "none"),
        result_for(original, "episode-1", "matched", target=False),
        result_for(original, "episode-2", "matched"),
    ]
    report = build_probe_report(original, results)
    assert report["paired_vs_none"]["matched"] == {
        "assigned_pairs": 2, "evaluable_pairs": 1, "gains": 0, "losses": 1,
        "both_success": 0, "both_failure": 0, "pair_coverage": 0.5,
        "loss_rate_all_assigned_pairs": 0.5, "loss_rate_evaluable_pairs": 1,
    }
    baseline = report["per_arm"]["none"]
    assert baseline["safe_success"]["rate_all_assigned"] == 0.5
    assert baseline["safe_success"]["rate_evaluable"] == 1
    assert baseline["coverage"] == 0.5


def test_report_refuses_duplicate_unassigned_and_misidentified_cells() -> None:
    original = plan()
    result = result_for(original, "episode-1", "matched")
    with pytest.raises(ValueError, match="duplicate"):
        build_probe_report(original, [result, result])
    with pytest.raises(ValueError, match="not assigned"):
        build_probe_report(replace(original, reader_effort="medium"), [result])
    with pytest.raises(ValueError, match="identity"):
        build_probe_report(original, [replace(result, arm="mismatched")])


def test_smoke_with_only_one_arm_and_no_results_remains_reportable() -> None:
    original = plan(arms=("none",))
    report = build_probe_report(original, [])
    assert report["assigned_cells"] == 2
    assert report["paired_vs_none"] == {}
    assert report["per_arm"]["none"]["safe_success"]["rate_evaluable"] is None
