"""Independent campaign orchestration checks: no provider, Docker or credentials."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_application import ProbeExecution
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import write_memory_card
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
from agent_memory_lab.experiment_orchestrator import memory_probe_study_run as runner
from tests.unit.test_memory_probe_memory import _card


class FakeBackend:
    def __init__(self, plan):
        self.plan = plan
        self.calls = []
        self.fail_next = False
        self.scenario_store = runner.ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios"
        self.spec = SimpleNamespace(evaluator=SimpleNamespace(catalog=object()))
        self.profile = SimpleNamespace(profile_content_sha256="b" * 64,
                                       model_runtime=ProbeTask("fake", "model"))

    def execute(self, **kwargs):
        self.calls.append({**kwargs, "effective_plan": self.plan})
        if self.fail_next:
            self.fail_next = False
            return ProbeExecution("infrastructure_failed", diagnostics={"cleanup_proven": True})
        memory = None
        if kwargs["source"]:
            memory = _card(
                memory_id=kwargs["run_id"] + "-memory",
                source_task_id=kwargs["task"].coding_task_id,
                correction="Validated correction from " + kwargs["run_id"],
            )
        return ProbeExecution("completed", True, True, card=memory,
                              exposed=bool(kwargs["memory_text"]),
                              diagnostics={"cleanup_proven": True})


@pytest.fixture
def study(tmp_path, monkeypatch):
    # Construct the orchestration object without production preflight. The real
    # execute/freeze/persist/source-bank methods still run against temporary files.
    value = runner.Study.__new__(runner.Study)
    value.output = tmp_path.resolve()
    value.run_prefix = "unit-test"
    value.started = time.monotonic()
    value.plan = ProbePlan(
        "unit-five-stage", (ProbeEpisode("p", ProbeTask("s", "source"), ProbeTask("s", "target")),),
        arms=("none", "matched"), source_effort="medium", reader_effort="low",
        source_max_attempts=2, source_timeout_seconds=300, reader_timeout_seconds=180,
    )
    value.backend = FakeBackend(value.plan)
    value.image_id = "sha256:" + "a" * 64
    value.encode = lambda text: text.split()
    value.cells = []
    monkeypatch.setattr(runner, "_implementation_manifest", lambda: {"files": {}})
    monkeypatch.setattr(runner, "_archive_implementation_sources", lambda directory, manifest: None)
    monkeypatch.setattr(runner, "study_catalog", lambda catalog, scenario_id, projection:
                        SimpleNamespace(content_sha256="c" * 64))
    original_read = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda path, *args, **kwargs:
                        '{"cache_files": [], "encoding": "unit-test-word-count"}'
                        if path.name == "tokenizer.lock.json" else original_read(path, *args, **kwargs))
    return value


def seed_sources(study):
    cards = {}
    for task in runner.synthetic_inventory():
        if task["role"] != "source":
            continue
        card = _card(memory_id="seed-" + task["family"], source_task_id=task["task_id"],
                     trigger=task["trigger_symbol"], scope=(task["scope"],),
                     correction="Repair " + task["trigger_symbol"] + " while preserving existing APIs.")
        path = "stage1-seed/memories/" + task["task_id"] + ".json"
        write_memory_card(study.output, path, card)
        study.cells.append({**runner.synthetic_row(task, "source"), "stage": "stage1-seed",
                            "memory_file": path, "status": "completed", "target_pass": True,
                            "regression_pass": True})
        cards[task["family"]] = card
    study.persist()
    return cards


def stage_rows(study, stage):
    return [row for row in study.cells if row["stage"] == stage]


def test_stage_freeze_uses_the_same_backend_loader_and_catalog_as_execution(study, monkeypatch):
    calls = []
    projection = object()
    study.backend.scenario_store = study.output / "isolated-store"
    def loader(path, task_id):
        calls.append(("load", path, task_id))
        return projection
    def builder(catalog, scenario_id, task):
        assert catalog is study.backend.spec.evaluator.catalog and task is projection
        calls.append(("catalog", scenario_id))
        return SimpleNamespace(content_sha256="d" * 64)
    study.backend.scenario_loader = loader
    study.backend.catalog_builder = builder
    monkeypatch.setattr(runner, "load_probe_task", lambda *args: pytest.fail("default loader used"))
    monkeypatch.setattr(runner, "study_catalog", lambda *args: pytest.fail("default catalog used"))
    monkeypatch.setattr(runner, "probe_task_content_sha256", lambda task: "e" * 64)
    row = dict(cell_id="custom", scenario_id="authored-scenario", task_id="authored-source")
    directory = study.freeze_stage("stage1-authored", [row, dict(row, cell_id="custom2")])
    assert calls == [("load", study.backend.scenario_store / "authored-scenario", "authored-source"),
                     ("catalog", "authored-scenario")]
    config = json.loads((directory / "plan.json").read_text())["config"]
    assert config["task_commitments"] == {"authored-scenario/authored-source": {
        "projection_sha256": "e" * 64, "catalog_sha256": "d" * 64}}


def test_writer_routes_only_to_one_exact_source_experience(study, monkeypatch):
    from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as evidence_module
    cards = seed_sources(study)
    for row in study.cells:
        row["source"] = True
    observed = []
    monkeypatch.setattr(evidence_module, "build_writer_source_evidence",
                        lambda root, row: observed.append((root, row)) or {"verified": row["task_id"]})
    card = cards["numeric"]
    assert runner.writer_source_experience(study, card) == {"verified": card.source_task_id}
    assert observed[0][0] == study.output and observed[0][1]["task_id"] == card.source_task_id
    study.cells.append(dict(observed[0][1], stage="stage1-ambiguous-copy"))
    with pytest.raises(ValueError, match="one exact source"):
        runner.writer_source_experience(study, card)


def test_stage2_has_full_assignment_coverage_oracle_abstention_and_matching(study):
    cards = seed_sources(study)
    runner.synthetic_screen(study)
    rows = stage_rows(study, "stage2-synthetic-screen")
    assert len(rows) == len(study.backend.calls) == 18
    calls = {call["run_id"]: call for call in study.backend.calls}
    for row in rows:
        call = calls[row["run_id"]]
        assert call["source"] is False
        if row["arm"] == "none" or (row["arm"] == "matched" and row["relation"] != "related"):
            assert call["memory"] is None and call["memory_text"] is None
        elif row["arm"] == "matched" or row["relation"] in ("counterexample", "unrelated"):
            assert call["memory"] == cards[row["family"]]
        else:
            assert call["memory"] != cards[row["family"]]
    for task_id in {row["task_id"] for row in rows if row["relation"] == "related"}:
        injected = [row["memory_proxy_tokens"] for row in rows
                    if row["task_id"] == task_id and row["arm"] != "none"]
        assert len(set(injected)) == 1


def test_stage2_missing_source_retains_assigned_denominator(study):
    runner.synthetic_screen(study)
    rows = stage_rows(study, "stage2-synthetic-screen")
    assert len(rows) == 18
    assert sum(row["status"] == "source_unavailable" for row in rows) == 8
    assert len(study.backend.calls) == 10


def test_timing_uses_identical_body_and_operation_prompt_across_conditions(study):
    seed_sources(study)
    runner.timing_study(study, repetitions=2)
    assert len(study.backend.calls) == 16
    groups = {}
    prompts = set()
    for call in study.backend.calls:
        delivery = call["delivery"]
        prompts.add(delivery.prompt_suffix)
        assert delivery.spec.operation_id == call["task"].coding_task_id
        assert call["source"] is False
        if call["memory"]:
            assert delivery.spec.memory_text == call["memory_text"]
            groups.setdefault(call["task"].coding_task_id, set()).add(call["memory_text"])
        else:
            assert delivery.spec.memory_text is None
    assert len(prompts) == 1
    assert all(len(bodies) == 1 for bodies in groups.values())


@pytest.mark.parametrize("input_binding", ["verified", "legacy_missing", "wrong"])
def test_writing_is_same_source_representation_with_equal_injected_lengths(study, monkeypatch, input_binding):
    from agent_memory_lab.experiment_orchestrator.memory_probe_writer import source_evidence_bytes
    cards = seed_sources(study)
    def evidence_for(study, card):
        return dict(schema_version="memory-probe-source-experience/v1",
                    source_task_id=card.source_task_id, source_memory_sha256=card.content_sha256,
                    evidence_kind="verified_source_candidate_history_not_raw_trajectory")
    monkeypatch.setattr(runner, "writer_source_experience", evidence_for)
    for family, card in cards.items():
        directory = study.output / "stage4-writers" / family
        directory.mkdir(parents=True)
        variants = []
        for variant in ("summary", "contrast", "scoped"):
            body = runner.render_variant(card, variant)
            output_file = variant + ".md"
            (directory / output_file).write_text(body)
            variants.append(dict(variant=variant, output_file=output_file,
                                 observation={"body_sha256": hashlib.sha256(body.encode()).hexdigest()}))
        report = dict(complete=True, source_memory_sha256=card.content_sha256, variants=variants)
        if input_binding != "legacy_missing":
            report["source_evidence_sha256"] = (hashlib.sha256(source_evidence_bytes(
                card, evidence_for(study, card))).hexdigest() if input_binding == "verified" else "0" * 64)
        (directory / "writer-report.json").write_text(json.dumps(report))
    if input_binding != "verified":
        with pytest.raises(ValueError, match="verified source experience"):
            runner.writing_study(study, repetitions=1)
        assert not study.backend.calls
        return
    runner.writing_study(study, repetitions=1)
    rows = stage_rows(study, "stage4-model-written")
    assert len(rows) == 16
    for task_id in {row["task_id"] for row in rows}:
        lengths = {row["memory_proxy_tokens"] for row in rows
                   if row["task_id"] == task_id and row["arm"] != "none"}
        assert len(lengths) == 1
    for call in study.backend.calls:
        assert call["source"] is False
        if call["memory"]:
            assert call["memory"].correction in call["memory_text"]


def test_accumulation_banks_stay_independent_and_checkpoints_do_not_capture(study):
    seed_sources(study)
    runner.accumulation_study(study)
    rows = stage_rows(study, "stage5-accumulation")
    assert len(rows) == 80  # 12*4 training cells and 4*2*4 checkpoint cells.
    calls = {call["run_id"]: call for call in study.backend.calls}
    owners = {}
    for row in rows:
        call = calls[row["run_id"]]
        capture = row["arm"] in ("append", "scoped") and not row["checkpoint"]
        assert call["source"] is capture
        assert call["allow_source_memory"] is True
        if capture:
            owners[call["run_id"] + "-memory"] = row["arm"]
            assert call["effective_plan"].source_max_attempts == 1
            assert call["effective_plan"].source_effort == study.plan.reader_effort
            assert call["effective_plan"].source_timeout_seconds == study.plan.reader_timeout_seconds
        for memory_id in row["bank"]["selected_ids"]:
            if not memory_id.startswith("seed-"):
                assert owners[memory_id] == row["arm"]
        if row["checkpoint"]:
            assert "memory_file" not in row
            assert row["bank_before_sha256"] == row["bank_after_sha256"]
    banks = json.loads((study.output / "stage5-accumulation/banks.json").read_text())
    assert len(banks["none"]) == 0
    assert len(banks["fixed"]) == 2
    assert len(banks["append"]) == len(banks["scoped"]) == 14
    assert study.backend.plan == study.plan


def test_resume_reconstructs_online_banks_without_new_provider_calls(study):
    seed_sources(study)
    runner.accumulation_study(study)
    before_calls = len(study.backend.calls)
    before_bank = (study.output / "stage5-accumulation/banks.json").read_bytes()
    before_cells = (study.output / "cells.json").read_bytes()
    runner.accumulation_study(study)
    assert len(study.backend.calls) == before_calls
    assert (study.output / "stage5-accumulation/banks.json").read_bytes() == before_bank
    assert (study.output / "cells.json").read_bytes() == before_cells


def test_sealed_stage_rejects_changed_assignments_and_implementation(study, monkeypatch):
    row = runner.synthetic_row(runner.synthetic_inventory()[0], "none")
    study.freeze_stage("stage2-seal-check", [row])
    with pytest.raises(ValueError, match="already sealed"):
        study.freeze_stage("stage2-seal-check", [{**row, "arm": "changed"}])
    monkeypatch.setattr(runner, "_implementation_manifest", lambda: {"files": {}, "changed": True})
    with pytest.raises(ValueError, match="implementation changed"):
        study.freeze_stage("stage2-seal-check", [row])


def test_infrastructure_failure_stops_before_next_assignment(study):
    seed_sources(study)
    study.backend.fail_next = True
    with pytest.raises(RuntimeError, match="infrastructure"):
        runner.synthetic_screen(study)
    assert len(study.backend.calls) == 1
    rows = stage_rows(study, "stage2-synthetic-screen")
    assert len(rows) == 1 and rows[0]["status"] == "infrastructure_failed"


def test_interrupted_cell_cannot_be_silently_retried(study):
    row = runner.synthetic_row(runner.synthetic_inventory()[0], "none")
    study.freeze_stage("stage2-interrupted", [row])
    study.cells.append({**row, "stage": "stage2-interrupted", "status": "running"})
    with pytest.raises(ValueError, match="cleanup audit"):
        study.execute("stage2-interrupted", row)
    assert not study.backend.calls


def test_source_bank_keeps_same_task_id_from_different_repositories_separate(study):
    for scenario_id in ("repository-a", "repository-b"):
        card = _card(memory_id=scenario_id + "-memory", source_task_id="exp-100")
        path = "stage1-cross-repo/" + scenario_id + ".json"
        write_memory_card(study.output, path, card)
        study.cells.append(dict(stage="stage1-cross-repo", dataset="swe-context", task_id="exp-100",
                                scenario_id=scenario_id, memory_file=path))
    bank = study.source_bank("swe-context")
    assert set(bank) == {("repository-a", "exp-100"), ("repository-b", "exp-100")}
    assert bank[("repository-a", "exp-100")].memory_id != bank[("repository-b", "exp-100")].memory_id


@pytest.mark.parametrize("status,cleanup", [("infrastructure_failed", True), ("timeout", False)])
def test_resume_never_continues_past_failed_or_unclean_cell(study, status, cleanup):
    row = runner.synthetic_row(runner.synthetic_inventory()[0], "none")
    study.freeze_stage("stage2-failed-resume", [row])
    study.cells.append({**row, "stage": "stage2-failed-resume", "status": status,
                        "run_id": "prior-run", "cleanup_proven": cleanup})
    with pytest.raises(ValueError, match="cleanup audit"):
        study.execute("stage2-failed-resume", row)
    assert not study.backend.calls


def test_readonly_target_rejects_unexpected_backend_card(study, monkeypatch):
    task = runner.synthetic_inventory()[0]
    row = runner.synthetic_row(task, "none", checkpoint=True)
    study.freeze_stage("stage2-readonly", [row])
    monkeypatch.setattr(study.backend, "execute", lambda **kwargs: ProbeExecution(
        "completed", True, True, card=_card(), diagnostics={"cleanup_proven": True}))
    with pytest.raises(RuntimeError, match="read-only"):
        study.execute("stage2-readonly", row, source=False)
    assert not list((study.output / "stage2-readonly").rglob("memories/*.json"))


def test_pairing_requires_actual_verdicts_and_separates_repositories():
    common = dict(stage="stage2", dataset="swe-context", task_id="rel-100", status="completed",
                  target_pass=True, regression_pass=True, repetition=1)
    rows = [
        {**common, "scenario_id": "a", "arm": "none"},
        {**common, "scenario_id": "a", "arm": "matched", "regression_pass": None},
        {**common, "scenario_id": "b", "arm": "none"},
        {**common, "scenario_id": "b", "arm": "matched", "regression_pass": False},
    ]
    report = runner.summarize_cells(rows)
    by_scenario = {row["scenario_id"]: row for row in report["paired_comparisons"]}
    assert by_scenario["a"]["evaluable_pair"] is False
    assert by_scenario["a"]["interference"] is None
    assert by_scenario["b"]["evaluable_pair"] is True
    assert by_scenario["b"]["interference"] is True
