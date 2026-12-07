"""Pandas replay lifecycle using fake sessions and source-only writer callbacks."""
from dataclasses import asdict, replace
import json
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import (
    CuratorDecision, PublicMemoryQuery,
)
from agent_memory_lab.experiment_orchestrator.pandas_probe_replay import (
    PROBE, ROOT, SCENARIO, SOURCE, UPDATE, UPSTREAM, _hash, public_probe_query, run_replay,
)
from tests.unit.test_pandas_memory_bank import card, source


def safe(task=SOURCE, stage="stage1-source", cell_id="source-a"):
    return {"scenario_id": SCENARIO, "task_id": task, "source": True,
            "status": "completed", "target_pass": True, "regression_pass": True,
            "cleanup_proven": True, "stage": stage, "cell_id": cell_id}


class FakeStudy:
    def __init__(self, tmp_path):
        self.output = tmp_path / "campaign"
        self.output.mkdir()
        self.cells = [safe()]
        self.backend = SimpleNamespace(success_capture=False, scenario_store=tmp_path,
            profile=SimpleNamespace(profile_contract_id="pandas-offline-minimum-v1",
                                    profile_content_sha256="a" * 64))
        self.plan = SimpleNamespace(source_effort="low", reader_effort="low", writer_effort="low",
            source_max_attempts=2, source_timeout_seconds=600, reader_timeout_seconds=600)
        self.encode = lambda text: text.split()
        self.calls, self.stages = [], {}
        self.update_safe = True

    def freeze_stage(self, stage, rows, notes):
        (self.output / stage).mkdir()
        self.stages[stage] = {"rows": rows, "notes": notes}

    def execute(self, stage, row, **kwargs):
        self.calls.append((stage, row, kwargs))
        result = {**row, "stage": stage, "source": kwargs.get("source", False),
                  "status": "completed", "cleanup_proven": True,
                  "target_pass": self.update_safe if row["task_id"] == UPDATE else False,
                  "regression_pass": True, "private_probe_feedback": "never pass to writer"}
        self.cells.append(result)
        return result, None


def query_loader(_):
    query = PublicMemoryQuery("pandas", UPSTREAM, card().paths, ("DataFrame.groupby",), ("missing",))
    return query, {"query": asdict(query), "query_sha256": _hash(asdict(query))}


def writer_calls():
    calls = []
    def capture(study, cell, *, writer_id, upstream_revision):
        calls.append({"task": cell["task_id"], "writer_id": writer_id,
                      "cell": cell, "upstream": upstream_revision})
        assert cell["task_id"] in (SOURCE, UPDATE)
        # Only the independently generated source cell is passed, not C0 probe cells.
        assert cell.get("checkpoint") != "c0"
        return (card(writer_id + "-1", upstream_revision=UPSTREAM,
                     correction="New source finding" if cell["task_id"] == UPDATE else "Seed finding",
                     sources=(source(cell["task_id"]),)),)
    return capture, calls


def run(study, capture, curator=lambda _: CuratorDecision("KEEP", rationale="Actual fake writer decision"), **kwargs):
    return run_replay(study, replay_id="pilot001", capture=capture, curator=curator,
                      query_loader=query_loader, **kwargs)


def test_replay_has_one_common_feed_six_readonly_probes_and_same_frozen_query(tmp_path):
    study = FakeStudy(tmp_path)
    capture, writes = writer_calls()
    curations = []
    result = run(study, capture, curator=lambda request: (
        curations.append(request) or CuratorDecision("KEEP", rationale="Keep distinct experiences")))
    assert result["status"] == "completed" and result["independent_probe_tasks"] == 1
    assert [(row["task_id"], row["arm"]) for _, row, _ in study.calls] == [
        (PROBE, "none"), (PROBE, "fixed"), (UPDATE, "source"),
        (PROBE, "none"), (PROBE, "fixed"), (PROBE, "append"), (PROBE, "maintained")]
    assert [call["task"] for call in writes] == [SOURCE, UPDATE]
    assert len(curations) == 1
    assert all(s.source_task in (SOURCE, UPDATE) for c in (
        curations[0].new_card, *curations[0].overlapping_cards) for s in c.sources)
    probe_calls = [call for call in study.calls if call[1]["task_id"] == PROBE]
    assert len({kwargs["bank_facts"]["query_sha256"] for _, _, kwargs in probe_calls}) == 1
    for _, row, kwargs in probe_calls:
        facts = kwargs["bank_facts"]
        assert kwargs["source"] is False and facts["write_enabled"] is False
        assert facts["bank_before_sha256"] == facts["bank_after_sha256"]
        if row["arm"] == "none":
            assert kwargs["card"] is None and kwargs["body"] is None
        else:
            assert kwargs["body"] == kwargs["card"].body
    update_call = study.calls[2]
    assert update_call[2] == {"source": True}
    directory = study.output / "replays/pilot001"
    fixed0 = json.loads((directory / "banks/c0/fixed.json").read_text())
    fixed1 = json.loads((directory / "banks/c1/fixed.json").read_text())
    assert fixed0["entries"] == fixed1["entries"]
    append1 = json.loads((directory / "banks/c1/append.json").read_text())
    maintained1 = json.loads((directory / "banks/c1/maintained.json").read_text())
    assert len(append1["entries"]) == len(maintained1["entries"]) == 2
    assert append1["history"][0]["input_card_hashes"] == maintained1["history"][0]["input_card_hashes"]
    assert len(list((directory / "retrieval").glob("*/*.json"))) == 6
    assert (directory / "implementation-source/experiment_orchestrator/pandas_probe_replay.py").is_file()


@pytest.mark.parametrize("mode,expected", [("missing_source", "stopped_no_safe_seed_source"),
    ("unsafe_source", "stopped_no_safe_seed_source"), ("empty_seed", "stopped_no_usable_seed")])
def test_missing_safe_seed_never_runs_empty_controls(tmp_path, mode, expected):
    study = FakeStudy(tmp_path)
    if mode == "missing_source":
        study.cells = []
    if mode == "unsafe_source":
        study.cells[0]["regression_pass"] = False
    result = run(study, lambda *args, **kwargs: ())
    assert result["status"] == expected
    assert study.calls == [] and "c0" in result["not_started"]


@pytest.mark.parametrize("mode,expected", [("unsafe", "stopped_no_safe_update"),
                                         ("empty", "stopped_no_usable_update")])
def test_no_update_stops_before_repeated_identical_four_arm_comparison(tmp_path, mode, expected):
    study = FakeStudy(tmp_path)
    study.update_safe = mode != "unsafe"
    capture, writes = writer_calls()
    def controlled(study, cell, **kwargs):
        if mode == "empty" and cell["task_id"] == UPDATE:
            return ()
        return capture(study, cell, **kwargs)
    result = run(study, controlled)
    assert result["status"] == expected and result["not_started"][-1] == "c1"
    assert len(study.calls) == 3
    assert len(writes) == 1


def test_curator_is_required_and_execution_failure_does_not_fake_keep_result(tmp_path):
    study = FakeStudy(tmp_path)
    capture, _ = writer_calls()
    with pytest.raises(ValueError, match="curator callbacks"):
        run(study, capture, curator=None)
    assert study.calls == []
    def failing(_):
        raise RuntimeError("simulated writer did not complete")
    result = run(study, capture, curator=failing)
    assert result["status"] == "stopped_curator_failed"
    assert result["not_started"] == ["c1"] and len(study.calls) == 3


def test_existing_replay_is_never_overwritten_or_silently_reexecuted(tmp_path):
    study = FakeStudy(tmp_path)
    capture, writes = writer_calls()
    run(study, capture)
    original = (study.output / "replays/pilot001/result.json").read_bytes()
    with pytest.raises(FileExistsError):
        run(study, capture)
    assert len(writes) == 2 and len(study.calls) == 7
    assert (study.output / "replays/pilot001/result.json").read_bytes() == original


def test_invalid_curator_candidate_is_audited_as_rejection_not_a_fake_keep(tmp_path):
    study = FakeStudy(tmp_path)
    capture, _ = writer_calls()
    def invalid(_):
        raise ValueError("writer output failed admission")
    result = run(study, capture, curator=invalid)
    assert result["status"] == "completed" and len(study.calls) == 7
    bank = json.loads((study.output / "replays/pilot001/banks/c1/maintained.json").read_text())
    record = json.loads(bank["history"][0]["curator_records"][0])
    assert record["validation"] == "rejected" and record["decision"] is None
    assert any(event["event"] == "curator_candidates_rejected" for event in result["events"])


def test_curator_infrastructure_failure_prevents_all_later_provider_callbacks(tmp_path):
    study = FakeStudy(tmp_path)
    capture, _ = writer_calls()
    def multiple(study, cell, **kwargs):
        cards = capture(study, cell, **kwargs)
        if cell["task_id"] == UPDATE:
            return cards + (replace(cards[0], id=cards[0].id + "-second", correction="Second new finding"),)
        return cards
    calls = []
    def infrastructure_failure(request):
        calls.append(request)
        raise RuntimeError("cleanup unknown")
    result = run(study, multiple, curator=infrastructure_failure)
    assert result["status"] == "stopped_curator_failed"
    assert len(calls) == 1 and len(study.calls) == 3


def test_public_query_is_from_info_public_text_and_pinned_distinct_baseline():
    root = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios" / SCENARIO
    query, facts = public_probe_query(root)
    assert query.repo == "pandas" and query.upstream_revision == UPSTREAM
    assert "pandas/core/groupby/groupby.py" in query.paths
    assert facts["probe_baseline_revision"] == "fc4b4437055651a7147103f9df5048b75f77a3c9"
    assert facts["specification_path"].startswith("public/")
    assert facts["query_sha256"] == _hash(asdict(query))
