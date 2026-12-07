import json
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task
from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import prepare_probe_sandbox_directories
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import CuratorRequest
from agent_memory_lab.experiment_orchestrator.pandas_memory_writer import (
    MAX_OUTPUT_BYTES, MAX_SOURCE_EVIDENCE_BYTES, PandasWriterOutputCollector,
    build_pandas_writer_bundle, capture_cards, curator_decision, evidence_bytes,
    pandas_writer_catalog, parse_output, writer_prompt,
)
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from tests.unit.test_pandas_memory_bank import card, count, source


def body(original=None):
    original = original or card()
    return {name: value for name, value in original.to_dict().items()
            if name not in {"id", "repo", "upstream_revision", "sources", "validation_status"}}


def capture():
    return json.loads(json.dumps({"cards": [body()]}))


def admit(payload):
    return capture_cards(payload, source=source(), repo="pandas", upstream_revision="r1",
                         card_id_prefix="source-1-card", token_count=count,
                         allowed_symbols=("DataFrame.groupby",),
                         allowed_paths=("pandas/core/groupby/groupby.py",))


def position(snapshot):
    return SimpleNamespace(_candidate_snapshots={"candidate": snapshot}, session_id="fresh-writer",
        _snapshot_root=snapshot.parent / "frozen",
        _last_phase_evidence=SimpleNamespace(authoritative_gateway_close=SimpleNamespace(
            model_request_count=2, input_tokens=200, output_tokens=100)))


def fixture(tmp_path):
    evidence = {"source_task": "source-1", "public_issue": "Preserve missing groups", "candidate_history": []}
    bundle = build_pandas_writer_bundle(tmp_path / "scenarios", evidence)
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "evidence.json").write_bytes(evidence_bytes(evidence))
    prepare_probe_sandbox_directories(snapshot.resolve())
    shutil.copytree(snapshot, tmp_path / "frozen/task-entry")
    (snapshot / "memory.txt").write_text(json.dumps(capture()))
    collector = PandasWriterOutputCollector(bundle, admit=admit)
    return bundle, snapshot, collector


@pytest.mark.parametrize("kind", ["capture", "curate"])
def test_bundle_freezes_only_evidence_and_has_independent_pinned_contract(tmp_path, kind):
    evidence = {"source": "Only allowed observations"}
    bundle = build_pandas_writer_bundle(tmp_path / "bundles", evidence, kind=kind)
    scenario = load_repository_scenario(bundle.scenario_root)
    assert len(scenario.coding_tasks) == 1
    task = scenario.coding_tasks[0]
    assert task.coding_task_id == bundle.task_id == "writer-" + kind
    assert task.reference_solution_path is None
    projection = load_probe_task(bundle.scenario_root, bundle.task_id)
    assert len(projection.guards_for_task(1)) == 1
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "-q", str(bundle.scenario_root / "private/repository_bundles/repository.bundle"), str(checkout)], check=True)
    tracked = subprocess.run(["git", "-C", str(checkout), "ls-files"], capture_output=True, text=True, check=True).stdout.splitlines()
    assert tracked == ["evidence.json"]
    assert (checkout / "evidence.json").read_bytes() == evidence_bytes(evidence)
    manifest = json.loads((bundle.scenario_root / "writer-input-manifest.json").read_text())
    assert manifest["evidence_sha256"] == bundle.source_evidence_sha256
    assert manifest["coding_metrics"] is False
    assert "Internet access is disabled" in writer_prompt(kind)
    assert "no future target" in writer_prompt(kind)
    with pytest.raises(FileExistsError):
        build_pandas_writer_bundle(tmp_path / "bundles", evidence, kind=kind)


def test_evidence_inclusive_byte_bound_and_canonical_encoding():
    data = {"value": ""}
    data["value"] = "a" * (MAX_SOURCE_EVIDENCE_BYTES - len(evidence_bytes(data)))
    assert len(evidence_bytes(data)) == MAX_SOURCE_EVIDENCE_BYTES
    data["value"] += "a"
    with pytest.raises(ValueError, match="bounded"):
        evidence_bytes(data)
    with pytest.raises(ValueError):
        evidence_bytes({"notfinite": float("nan")})


@pytest.mark.parametrize("raw", [
    b'{"cards":[],"cards":[]}', b'{"cards":NaN}', b'[]', b'```json\n{}\n```',
    b'{"cards":[],"id":"invented"}', b'\xff', b'', b'x' * (MAX_OUTPUT_BYTES + 1),
])
def test_strict_json_rejects_duplicates_nonfinite_extra_fields_and_oversize(raw):
    with pytest.raises((ValueError, UnicodeError)):
        parse_output(raw, "capture")


def test_capture_attaches_only_controller_provenance_and_enforces_card_budget():
    payload = capture()
    cards = admit(payload)
    assert cards[0].id == "source-1-card-1" and cards[0].sources == (source(),)
    assert cards[0].repo == "pandas" and cards[0].upstream_revision == "r1"
    assert cards[0].validation_status == "source_validated"
    payload["cards"][0]["sources"] = [{"source_task": "invented"}]
    with pytest.raises(ValueError):
        admit(payload)
    with pytest.raises(ValueError, match="250"):
        capture_cards(capture(), source=source(), repo="pandas", upstream_revision="r1",
                      card_id_prefix="id", token_count=lambda _: 251,
                      allowed_symbols=("DataFrame.groupby",),
                      allowed_paths=("pandas/core/groupby/groupby.py",))
    assert admit({"cards": []}) == ()


def test_capture_rejects_more_than_three_and_missing_restrictions():
    with pytest.raises(ValueError):
        admit({"cards": capture()["cards"] * 4})
    payload = capture()
    payload["cards"][0]["avoid"] = []
    with pytest.raises(ValueError):
        admit(payload)


def test_curator_json_attaches_exact_participant_sources_and_engine_validates_merge():
    old = card()
    new = card("c2", correction="Keep missing keys", sources=(source("source-2"),))
    request = CuratorRequest(new, (old,))
    payload = {"action": "MERGE", "card_ids": ["c1"], "merged_body": body(new), "rationale": "Compatible observations"}
    result = curator_decision(payload, request=request, token_count=count)
    assert result.merged_card.id == "c2"
    assert set(result.merged_card.sources) == set(old.sources + new.sources)
    payload["merged_body"]["avoid"] = ["A weaker guard"]
    with pytest.raises(ValueError, match="restrictions"):
        curator_decision(payload, request=request, token_count=count)
    payload["card_ids"] = ["not-given"]
    with pytest.raises(ValueError, match="not present"):
        curator_decision(payload, request=request, token_count=count)


@pytest.mark.parametrize("kind", ["capture", "curate"])
def test_generated_evaluator_runs_checks_and_rejects_changed_input(tmp_path, kind):
    bundle = build_pandas_writer_bundle(tmp_path / "bundles", {"source": "observed"}, kind=kind)
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "-q", str(bundle.scenario_root / "private/repository_bundles/repository.bundle"), str(checkout)], check=True)
    subprocess.run(["git", "-C", str(checkout), "apply", str(bundle.scenario_root / "private/hidden_tests/writer-contract.patch")], check=True)
    script = "import runpy; tests=runpy.run_path('tests/test_pandas_writer_contract.py');tests['test_writer_input_unchanged']();tests['test_writer_output_format']()"
    def run():
        return subprocess.run([sys.executable, "-B", "-c", script], cwd=checkout, capture_output=True)
    assert run().returncode != 0
    payload = capture() if kind == "capture" else {"action": "KEEP", "card_ids": [], "merged_body": None, "rationale": "Uncertain"}
    (checkout / "memory.txt").write_text(json.dumps(payload))
    result = run()
    assert result.returncode == 0, result.stderr
    (checkout / "evidence.json").write_text("modified")
    assert run().returncode != 0


def test_collector_requires_same_run_filter_then_reports_validated_output_and_cost(tmp_path):
    bundle, snapshot, collector = fixture(tmp_path)
    assert collector.observe(position(snapshot))["status"] == "writer_output_invalid"
    inspected = []
    collector.bind_secret_filter(inspected.append)
    observed = collector.observe(position(snapshot))
    assert observed["status"] == "writer_output_valid"
    assert collector.value == admit(capture())
    assert collector.body == inspected[0].decode()
    assert observed["source_evidence_sha256"] == bundle.source_evidence_sha256
    assert observed["model_request_count"] == 2 and observed["input_tokens"] == 200
    assert observed["source_evidence_unchanged"] is True
    assert observed["semantic_faithfulness"] == "not_automatically_certified"
    assert collector.body not in json.dumps(observed)


@pytest.mark.parametrize("change", ["source", "extra_file", "symlink", "oversized", "bad_json", "engine_budget"])
def test_collector_rejects_changed_snapshot_or_invalid_output(tmp_path, change):
    _, snapshot, collector = fixture(tmp_path)
    collector.bind_secret_filter(lambda _: None)
    output = snapshot / "memory.txt"
    if change == "source":
        (snapshot / "evidence.json").write_text("changed")
    elif change == "extra_file":
        (snapshot / "extra.py").write_text("unexpected")
    elif change == "symlink":
        output.unlink()
        output.symlink_to(snapshot / "evidence.json")
    elif change == "oversized":
        output.write_bytes(b" " * (MAX_OUTPUT_BYTES + 1))
    elif change == "bad_json":
        output.write_text('{"cards": [], "cards": []}')
    else:
        collector.admit = lambda payload: capture_cards(payload, source=source(), repo="pandas",
            upstream_revision="r1", card_id_prefix="id", token_count=lambda _: 251,
            allowed_symbols=("DataFrame.groupby",),
            allowed_paths=("pandas/core/groupby/groupby.py",))
    observed = collector.observe(position(snapshot))
    assert observed["status"] == "writer_output_invalid"
    assert collector.body is None and collector.value is None


def test_collector_does_not_persist_rejected_secret_or_exception_prose(tmp_path):
    _, snapshot, collector = fixture(tmp_path)
    def reject(_):
        raise ValueError("secret-value-must-never-appear")
    collector.bind_secret_filter(reject)
    assert "secret-value" not in json.dumps(collector.observe(position(snapshot)))
    assert collector.body is None and collector.value is None


def test_catalog_rejects_nonwriter_scenario_before_projection():
    with pytest.raises(ValueError):
        pandas_writer_catalog(None, "real-coding-scenario", None)


def test_capture_refuses_invented_symbols_that_would_bypass_scope_gate():
    payload = capture()
    payload["cards"][0]["symbols"] = ["missing"]
    with pytest.raises(ValueError, match="source interfaces"):
        admit(payload)
    # A source-backed card can deliberately use only precise paths.
    payload["cards"][0]["symbols"] = []
    assert admit(payload)[0].symbols == ()


def test_capture_normalizes_source_paths_and_rejects_scope_expansion():
    payload = capture()
    payload["cards"][0]["paths"] = ["./pandas\\core\\groupby\\groupby.py"]
    assert admit(payload)[0].paths == ("pandas/core/groupby/groupby.py",)
    payload["cards"][0]["paths"] += ["pandas/io/csv.py"]
    with pytest.raises(ValueError, match="source production paths"):
        admit(payload)
    payload["cards"][0]["paths"] = ["../pandas/core/groupby/groupby.py"]
    with pytest.raises(ValueError, match="repository relative"):
        admit(payload)
    payload["cards"][0]["paths"] = []
    assert admit(payload)[0].symbols == ("DataFrame.groupby",)


def test_collector_accepts_actual_protected_directories_prepared_by_runtime(tmp_path):
    _, snapshot, collector = fixture(tmp_path)
    assert {".git", ".codex", ".agents"} <= {path.name for path in snapshot.iterdir()}
    assert prepare_probe_sandbox_directories(snapshot.resolve()) == ()
    collector.bind_secret_filter(lambda _: None)
    assert collector.observe(position(snapshot))["status"] == "writer_output_valid"


@pytest.mark.parametrize("mutation", ["added", "removed", "changed", "symlink"])
def test_collector_preserves_every_existing_harness_path(tmp_path, mutation):
    _, snapshot, collector = fixture(tmp_path)
    entry = snapshot.parent / "frozen/task-entry"
    for root in (entry, snapshot):
        (root / ".agents/guard.txt").write_text("controller supplied")
    collector.bind_secret_filter(lambda _: None)
    assert collector.observe(position(snapshot))["status"] == "writer_output_valid"
    guard = snapshot / ".agents/guard.txt"
    if mutation == "added":
        (snapshot / ".codex/new.txt").write_text("new")
    elif mutation == "removed":
        guard.unlink()
    elif mutation == "changed":
        guard.write_text("changed")
    else:
        guard.unlink()
        guard.symlink_to(snapshot / "evidence.json")
    assert collector.observe(position(snapshot))["status"] == "writer_output_invalid"
