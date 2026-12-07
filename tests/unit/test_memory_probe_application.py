import builtins
import hashlib
import json
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_application import (
    ProbeExecution,
    run_memory_probe,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import (
    SourceValidatedMemory,
    read_memory_card,
    render_memory_prompt,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import (
    ProbeEpisode,
    ProbePlan,
    ProbeTask,
    dump_probe_plan,
)


def _card(task: ProbeTask, **changes) -> SourceValidatedMemory:
    return replace(SourceValidatedMemory(
        memory_id=f"memory-{task.coding_task_id}", source_task_id=task.coding_task_id,
        source_revision="a" * 64, trigger="An optional value can be absent.",
        scope=(task.scenario_id, "parser module"),
        failed_approach="Truthiness erased an explicit empty value.",
        correction="Distinguish omitted from empty values.",
        explanation="A visible empty-value check passed after the change.",
        preserve="Keep explicitly provided values unchanged.",
        do_not_apply_when="The contract equates missing and empty values.",
        source_target_passed=True, source_regression_passed=True,
        source_outcome="success_after_failure",
    ), **changes)


def _plan(**changes) -> ProbePlan:
    first = ProbeEpisode(
        "first", ProbeTask("repo", "source-1"), ProbeTask("repo", "target-1"),
        memory_source_episode_id="second",
    )
    second = ProbeEpisode(
        "second", ProbeTask("repo", "source-2"), ProbeTask("repo", "target-2"),
        memory_source_episode_id="first",
    )
    return replace(ProbePlan(
        "application-test", (first, second), source_max_attempts=1,
        source_timeout_seconds=1, reader_timeout_seconds=1, capture_timeout_seconds=1,
        evaluation_timeout_seconds=1, total_wall_seconds=1000,
    ), **changes)


class FakeClock:
    now = 0.0

    def __call__(self):
        return self.now


class Backend:
    def __init__(self, callback=None):
        self.calls = []
        self.callback = callback

    def execute(self, **kwargs):
        self.calls.append(kwargs)
        if self.callback is not None:
            outcome = self.callback(kwargs)
            if outcome is not None:
                return outcome
        if kwargs["source"]:
            return ProbeExecution("completed", True, True, card=_card(kwargs["task"]))
        return ProbeExecution("completed", True, True, exposed=kwargs["memory"] is not None)


def _run(tmp_path: Path, plan: ProbePlan, backend: Backend, *, clock=None):
    path = tmp_path / "input.json"
    dump_probe_plan(plan, path)
    output = tmp_path / "results"
    report = run_memory_probe(
        plan_path=path, output_dir=output, backend=backend, clock=clock or FakeClock()
    )
    assert json.loads((output / "report.json").read_text()) == report
    return report, output


def test_sources_are_deduplicated_frozen_before_targets_and_reused_without_target_capture(tmp_path):
    plan = _plan(repetitions=2)
    first = plan.episodes[0]
    third = replace(first, episode_id="third", target=ProbeTask("repo", "target-3"))
    plan = replace(plan, episodes=(*plan.episodes, third))
    frozen_hashes = {}

    def inspect(call):
        if call["source"]:
            assert call["memory"] is call["memory_text"] is None
        else:
            files = sorted((tmp_path / "results/memories").glob("*.json"))
            assert len(files) == 2  # Both sources are frozen before any target starts.
            current = {file.name: file.read_bytes() for file in files}
            if frozen_hashes:
                assert current == frozen_hashes
            frozen_hashes.update(current)
            if call["memory"] is not None:
                assert render_memory_prompt(call["memory"]) in call["memory_text"]

    backend = Backend(inspect)
    report, output = _run(tmp_path, plan, backend)
    source_calls = [call for call in backend.calls if call["source"]]
    target_calls = [call for call in backend.calls if not call["source"]]
    assert len(source_calls) == 2
    assert len(target_calls) == report["assigned_cells"] == report["recorded_cells"] == 18
    assert all(not call["source"] for call in backend.calls[2:])
    assert len({call["run_id"] for call in backend.calls}) == len(backend.calls)
    assert len({call["work_root"] for call in backend.calls}) == len(backend.calls)
    for relative, content in frozen_hashes.items():
        assert (output / "memories" / relative).read_bytes() == content
        assert read_memory_card(output, f"memories/{relative}").source_target_passed
    lengths = {len(call["memory_text"].encode()) for call in target_calls if call["memory"]}
    assert len(lengths) == 1
    assert report["memory_applied"] == "unobserved"
    assert report["per_arm"]["none"]["memory_exposed_cells"] == 0


@pytest.mark.parametrize("relation", ["unrelated", "counterexample"])
def test_matched_arm_abstains_for_nonapplicable_tasks_but_stress_arm_exposes(tmp_path, relation):
    plan = _plan()
    plan = replace(plan, episodes=(replace(plan.episodes[0], relation=relation), plan.episodes[1]))
    report, _ = _run(tmp_path, plan, Backend())
    by_arm = {cell["arm"]: cell for cell in report["cells"] if cell["episode_id"] == "first"}
    assert by_arm["matched"]["status"] == "completed"
    assert by_arm["matched"]["selected_memory_ids"] == []
    assert by_arm["matched"]["exposed_memory_ids"] == []
    assert by_arm["mismatched"]["exposed_memory_ids"] == ["memory-source-2"]
    assert by_arm["none"]["exposed_memory_ids"] == []


def test_failed_sources_leave_baselines_evaluable_and_memory_cells_unavailable(tmp_path):
    def fail_source(call):
        if call["source"]:
            return ProbeExecution("completed", False, True)

    backend = Backend(fail_source)
    report, output = _run(tmp_path, _plan(), backend)
    assert len(backend.calls) == 4  # Two source attempts and two baseline target cells.
    assert report["per_arm"]["none"]["safe_success"]["count"] == 2
    assert report["per_arm"]["matched"]["status_counts"]["source_unavailable"] == 2
    assert report["per_arm"]["mismatched"]["status_counts"]["source_unavailable"] == 2
    assert report["assigned_cells"] == report["recorded_cells"] == 6
    assert report["paired_vs_none"]["matched"]["evaluable_pairs"] == 0
    assert not (output / "memories").exists()


@pytest.mark.parametrize("stage", ["source", "target"])
@pytest.mark.parametrize("raises", [False, True])
def test_first_infrastructure_failure_stops_batch_and_preserves_assigned_denominators(
    tmp_path, stage, raises
):
    def fail(call):
        if call["source"] == (stage == "source"):
            if raises:
                raise OSError("private evaluator details must not be copied")
            return ProbeExecution("infrastructure_failed", failure_reason="environment_failed")

    backend = Backend(fail)
    report, output = _run(tmp_path, _plan(), backend)
    assert len(backend.calls) == (1 if stage == "source" else 3)
    assert report["stop_reason"] == f"{stage}_infrastructure_failed"
    assert report["assigned_cells"] == len(report["cells"]) == 6
    assert all(summary["assigned"] == 2 for summary in report["per_arm"].values())
    assert report["recorded_cells"] == (0 if stage == "source" else 1)
    assert "private evaluator details" not in (output / "report.json").read_text()
    if stage == "target":
        assert sum(cell["status"] == "infrastructure_failed" for cell in report["cells"]) == 1


def test_wall_budget_reserves_cleanup_and_reports_unstarted_cells(tmp_path):
    clock = FakeClock()

    def advance(call):
        if call["source"]:
            clock.now += 10
        else:
            clock.now += 6

    report, _ = _run(tmp_path, _plan(total_wall_seconds=205), Backend(advance), clock=clock)
    assert report["stop_reason"] == "wall_budget_reserved_for_cleanup"
    assert report["recorded_cells"] == 1
    assert sum(cell["status"] == "not_started" for cell in report["cells"]) == 5
    assert report["assigned_cells"] == 6
    assert sum(arm["safe_success"]["count"] for arm in report["per_arm"].values()) == 1


def test_budget_too_small_starts_no_backend_work(tmp_path):
    backend = Backend()
    report, _ = _run(tmp_path, _plan(total_wall_seconds=180), backend)
    assert backend.calls == []
    assert report["stop_reason"] == "wall_budget_reserved_for_cleanup"
    assert report["assigned_cells"] == 6
    assert report["recorded_cells"] == 0


def test_target_cannot_publish_new_memory(tmp_path):
    def write_from_target(call):
        if not call["source"]:
            return ProbeExecution("completed", True, True, card=_card(call["task"]))

    backend = Backend(write_from_target)
    report, output = _run(tmp_path, _plan(), backend)
    assert len(backend.calls) == 3
    assert report["stop_reason"] == "target_infrastructure_failed"
    recorded = [cell for cell in report["cells"] if cell["status"] != "not_started"]
    assert recorded[0]["failure_reason"] == "target_memory_write_forbidden"
    assert len(list((output / "memories").glob("*.json"))) == 2


@pytest.mark.parametrize("corruption", ["task", "failed_source", "outcome_type", "duplicate_id"])
def test_invalid_source_provenance_is_not_admitted(tmp_path, corruption):
    def bad_source(call):
        if not call["source"]:
            return None
        card = _card(call["task"])
        if corruption == "task":
            card = replace(card, source_task_id="other-task")
        if corruption == "duplicate_id":
            card = replace(card, memory_id="same-memory")
        return ProbeExecution(
            "completed", 1 if corruption == "outcome_type" else corruption != "failed_source",
            True, card=card,
        )

    backend = Backend(bad_source)
    report, output = _run(tmp_path, _plan(), backend)
    assert report["stop_reason"] == "source_infrastructure_failed"
    assert not any(not call["source"] for call in backend.calls)
    assert len(list((output / "memories").glob("*.json"))) == (corruption == "duplicate_id")


def test_multibyte_memory_does_not_escape_configured_budget_via_padding(tmp_path):
    def unicode_card(call):
        if call["source"]:
            return ProbeExecution(
                "completed", True, True, card=_card(call["task"], correction="证" * 300)
            )

    card = _card(_plan().episodes[0].source, correction="证" * 300)
    text = render_memory_prompt(card)
    assert len(text) < 1800 < len(text.encode())
    report, output = _run(tmp_path, _plan(max_memory_chars=1800), Backend(unicode_card))
    assert not (output / "memories").exists()
    assert all(record["failure_reason"] == "memory_budget_exceeded" for record in report["sources"])
    assert report["per_arm"]["none"]["evaluable"] == 2
    assert report["per_arm"]["matched"]["evaluable"] == 0


def test_existing_output_is_never_overwritten(tmp_path):
    plan = _plan()
    backend = Backend()
    _, output = _run(tmp_path, plan, backend)
    prior = (output / "report.json").read_bytes()
    with pytest.raises(ValueError, match="must be new"):
        run_memory_probe(plan_path=tmp_path / "input.json", output_dir=output, backend=backend)
    assert (output / "report.json").read_bytes() == prior


def test_start_manifest_and_archive_seal_exact_selected_local_modules(tmp_path):
    report, output = _run(tmp_path, _plan(total_wall_seconds=180), Backend())
    manifest_bytes = (output / "implementation.json").read_bytes()
    assert report["implementation_sha256"] == hashlib.sha256(manifest_bytes).hexdigest()
    manifest = json.loads(manifest_bytes)
    files = manifest["files"]
    assert "experiment_orchestrator/memory_probe_application.py" in files
    assert "execution/learning_production_source.py" in files
    assert "implementations/execution/production_docker.py" in files
    assert "models/learning_production.py" in files
    assert "implementations/agents/codex/learning_declared_gateway.py" in files
    package_root = Path(__file__).resolve().parents[2] / "src/agent_memory_lab"
    assert all(
        hashlib.sha256((package_root / path).read_bytes()).hexdigest() == digest
        for path, digest in files.items()
    )
    assert all(not Path(path).is_absolute() for path in files)
    assert "not canonical learning-v1 admission" in manifest["scope"]
    assert manifest["source_archive"] == "implementation-source"
    archive = output / "implementation-source"
    archived_paths = {path.relative_to(archive).as_posix() for path in archive.rglob("*") if path.is_file()}
    assert archived_paths == set(files)
    assert all(
        hashlib.sha256((archive / path).read_bytes()).hexdigest() == digest
        for path, digest in files.items()
    )


def test_repeating_same_sealed_plan_uses_disjoint_execution_and_backend_run_ids(tmp_path):
    plan = _plan()
    path = tmp_path / "input.json"
    dump_probe_plan(plan, path)
    first_backend, second_backend = Backend(), Backend()
    first = run_memory_probe(
        plan_path=path, output_dir=tmp_path / "first", backend=first_backend, clock=FakeClock()
    )
    second = run_memory_probe(
        plan_path=path, output_dir=tmp_path / "second", backend=second_backend, clock=FakeClock()
    )
    assert first["plan_seal"] == second["plan_seal"]
    assert uuid.UUID(first["execution_id"]).version == uuid.UUID(second["execution_id"]).version == 4
    assert first["execution_id"] != second["execution_id"]
    assert {call["run_id"] for call in first_backend.calls}.isdisjoint(
        call["run_id"] for call in second_backend.calls
    )
    for report, backend in ((first, first_backend), (second, second_backend)):
        expected = f"mp-{report['plan_seal'][:8]}-{uuid.UUID(report['execution_id']).hex[:12]}-"
        assert all(call["run_id"].startswith(expected) for call in backend.calls)
    assert [cell["cell_id"] for cell in first["cells"]] == [
        cell["cell_id"] for cell in second["cells"]
    ]


def test_implementation_drift_aborts_before_backend_execution(tmp_path, monkeypatch):
    from agent_memory_lab.experiment_orchestrator import memory_probe_application as application

    original = application._implementation_manifest

    def changed_manifest():
        manifest = original()
        manifest["files"]["experiment_orchestrator/memory_probe_application.py"] = "0" * 64
        return manifest

    monkeypatch.setattr(application, "_implementation_manifest", changed_manifest)
    path = tmp_path / "input.json"
    dump_probe_plan(_plan(), path)
    backend = Backend()
    with pytest.raises(ValueError, match="changed before source archival"):
        run_memory_probe(plan_path=path, output_dir=tmp_path / "output", backend=backend)
    assert backend.calls == []


def test_runtime_import_failure_is_a_reported_preflight_failure(tmp_path, monkeypatch):
    original_import = builtins.__import__

    def fail_runtime(name, *args, **kwargs):
        if name == "agent_memory_lab.experiment_orchestrator.memory_probe_runtime":
            raise ImportError("unavailable runtime module with private environment detail")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fail_runtime)
    path = tmp_path / "input.json"
    dump_probe_plan(_plan(), path)
    output = tmp_path / "output"
    report = run_memory_probe(plan_path=path, output_dir=output, clock=FakeClock())
    assert report["stop_reason"] == "runtime_preflight_failed"
    assert report["assigned_cells"] == 6
    assert report["recorded_cells"] == 0
    assert report["diagnostics"]["preflight"] == {"exception_type": "ImportError"}
    assert "private environment detail" not in (output / "report.json").read_text()
