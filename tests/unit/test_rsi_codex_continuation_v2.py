"""Synthetic pinned-card/checkpoint metadata; no native/provider or scenario I/O."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.rsi_memory_study import codex_continuation_v2 as c
from tools.rsi_memory_study import codex_continuation as legacy
from tools.rsi_memory_study import run_five_repo
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import write_transferable_memory_card
from test_memory_probe_memory_v2 import card


@pytest.fixture(autouse=True)
def synthetic_only(monkeypatch):
    import socket, subprocess, sys
    def forbidden(*args, **kwargs):
        pytest.fail("synthetic checkpoint test attempted an external actor")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    scenarios = Path(__file__).resolve().parents[2] / "benchmarks/coding_agent_memory_continuity/repository_scenarios"
    active, denied = [True], []
    def guard(event, args):
        if (active[0] and event in ("open", "os.scandir", "os.listdir") and args and
                isinstance(args[0], (str, bytes, Path)) and
                Path(os.fsdecode(args[0])).resolve().is_relative_to(scenarios)):
            denied.append(event); raise AssertionError("real scenario I/O forbidden")
    sys.addaudithook(guard)
    try: yield
    finally:
        active[0] = False
        assert denied == []


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True))


def entrypoint():
    if not os.environ.get("CHECKPOINT_V2_BASELINE"):
        return run_five_repo
    path = Path(os.environ["CHECKPOINT_V2_BASELINE"])
    spec = importlib.util.spec_from_file_location("frozen_v2_red_entry", path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def test_explicit_v2_opt_in_rejects_foreign_provider_before_any_checkpoint_read(monkeypatch):
    module = entrypoint()
    monkeypatch.setattr(module, "load_extension", lambda *a: None)
    monkeypatch.setattr(module, "repo_spec", lambda *a: SimpleNamespace())
    with pytest.raises(ValueError, match="v2 checkpoint"):
        module.prepare("claude", "pylint", "unused", "a" * 64,
            continuation_checkpoint_v2="unused", continuation_checkpoint_v2_sha256="b" * 64)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    root = tmp_path.resolve(); monkeypatch.setattr(c, "ROOT", root); c._CACHE.clear()
    origin = root / c.ORIGIN; origin.mkdir(parents=True)
    pins = {"src/agent_memory_lab/synthetic.py": hashlib.sha256(b"# synthetic\n").hexdigest(),
        "tools/rsi_memory_study/multirepo_codex_audit.py": hashlib.sha256(b"# audit\n").hexdigest()}
    for name, raw in (("src/agent_memory_lab/synthetic.py", b"# synthetic\n"),
                      ("tools/rsi_memory_study/multirepo_codex_audit.py", b"# audit\n")):
        p = origin / "source-archive" / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(raw)
    epoch = c.canonical(pins)
    monkeypatch.setattr(c, "ORIGIN_EPOCH", epoch); monkeypatch.setattr(c, "SOURCE_COUNT", 2)
    rows = []
    for position in range(1, 11):
        task = "seq-6903" if position == 5 else "task-" + str(position)
        for arm in (("none", "memory") if position % 2 else ("memory", "none")):
            rows.append(dict(cell_id=f"p{position:02}-{arm}-{task}", task_id=task, scenario_id="synthetic-pylint",
                position=position, arm=arm, role="source" if arm == "memory" else "target",
                repetition=1, family="synthetic", dataset="development"))
    config = dict(schema="rsi-memory-v1.codex-multirepo-medium-sequence/v1", repo_spec={"repo_id": "pylint"},
        assignments=rows, initial_bank=[], historical_cards_allowed=False, trial_identity="old-trial",
        solver_seconds=900, scope="one complete initial sequence per arm; no stable rate or equal-total-cost claim")
    cells, bank = [], []
    for i, row in enumerate(rows[:9]):
        proof = dict(proof_valid=i < 8, formal_evidence_valid=i < 8, capture_admitted=row["arm"] == "memory",
            target_pass=True if i < 8 else None, regression_pass=True if i < 8 else None)
        cell = {**row, "run_id": "run-" + row["cell_id"], "stage": "stage", "status": "completed" if i < 8 else "infrastructure_failed",
            "cleanup_proven": True, "target_pass": True if i < 8 else None, "regression_pass": True if i < 8 else None,
            "memory_admitted": row["arm"] == "memory", "memory_written": row["arm"] == "memory", "sequence_audit": proof}
        if row["arm"] == "memory":
            value = replace(card(), memory_id="memory-" + str(row["position"]), source_task_id=row["task_id"])
            cell["memory_file"] = "cards/" + row["cell_id"] + ".json"
            (origin / "cards").mkdir(exist_ok=True)
            write_transferable_memory_card(origin, cell["memory_file"], value)
            bank.append(dict(memory_id=value.memory_id, sha256=value.content_sha256,
                source_scenario_id=row["scenario_id"], source_task_id=row["task_id"], source_position=row["position"],
                source_cell_id=row["cell_id"], source_run_id=cell["run_id"], memory_file=cell["memory_file"]))
        cells.append(cell)
        for name in ("work/" + row["cell_id"] + "/telemetry.json", "selections/" + row["cell_id"] + ".json",
                     "workflow-receipts/" + row["cell_id"] + ".json", "diagnostics/" + row["cell_id"] + ".json"):
            write(origin / "stage" / name, {})
    seal = dict(config=config, config_sha256=c.canonical(config), source_pins=pins, source_pins_sha256=epoch)
    write(origin / "sequence-seal.json", seal); write(origin / "cells.json", cells); write(origin / "bank.json", {"entries": bank})
    for name in ("expected-task-semantics.json", "scope-extension-manifest.json", "codex-task-environment-admission.json"):
        write(origin / name, {})
    write(root / "origin-plan.json", {"jobs": [{"output": c.ORIGIN, "configuration": config}]})
    for name in ("stop.json", "absence.json", "user-approval.json"):write(root / name, {})
    stop, absence = c._pin(root / "stop.json"), c._pin(root / "absence.json")
    auth = dict(schema="nine-repo.safe-cli-unscored-suffix-authorization/v1", execution_authorized=True,
        retry_started_primary_cells=False, native_cli_failure_unknown_continue=True, provider="codex", repo_id="pylint",
        protected_assignment_count=9, remaining_assignment_count=11, restored_bank_count=4,
        references={"origin_failure_closure": stop, "origin_owned_absence": absence,
            "origin_plan": c._pin(root / "origin-plan.json"), "latest_user_approval": c._pin(root / "user-approval.json")},
        failure_disposition=dict(cell_id="p05-none-seq-6903", T=None, R=None, formal_evidence_valid=False,
            original_proof_valid_preserved=False, retry=False, card_written=False))
    write(root / "authorization.json", auth)
    adapter = root / "artifacts/rsi-memory-v1/adapter.py"; adapter.parent.mkdir(parents=True, exist_ok=True)
    adapter.write_text("import json\ndef replay_prefix(origin_output, *, fresh=True):\n    assert fresh is True\n    return json.loads((origin_output / 'fixture-replay.json').read_text())\n")
    adapter_ref = c._pin(adapter)
    restored = [{**x, "origin_card": c._pin(origin / x["memory_file"]),
        "restored_memory_file": "restored-memory/" + x["source_cell_id"] + ".json"} for x in bank]
    admission = dict(cell_id="p05-none-seq-6903", eligible=True, formal_verdict_preserved_null=True,
        reason="provider_capacity_native_failure", native_completion_proven=False, input_integrity_proven=True,
        streams_grants_and_independent_cleanup_proven=True, known_blocking_disqualifier_observed=False,
        no_retry_or_memory_write=True, actual_native_exit_codes=[0, 1], stop_failure=stop, owned_absence=absence,
        authorization=auth["references"]["latest_user_approval"], role_inputs=[dict(role=role, session_start_input_sha256="d" * 64,
            session_start_input_bytes=20, sdk_argument={"input_sha256": "d" * 64, "input_bytes": 20},
            effective_argument={"input_sha256": "d" * 64, "input_bytes": 20}) for role in ("implementation", "review")])
    replay = dict(schema=c.REPLAY_SCHEMA, proof_valid=True, issues=[], origin_output=c.ORIGIN, source_epoch_sha256=epoch,
        model_calls=0, guard_denied_attempts={"unselected_scenario_io": 0, "process_or_socket": 0},
        historical_dependency_reproduction_complete=False, archive_source_count=2, archive_source_pins=pins,
        source_archive=c.ORIGIN + "/source-archive", loaded_archived_modules=[{"module": "agent_memory_lab.synthetic",
            "source": c._pin(origin / "source-archive/src/agent_memory_lab/synthetic.py")}], auxiliary_dependencies=[],
        records=[dict(assignment=row, run_id=cell["run_id"], cleanup_proven=True, proof=cell["sequence_audit"],
            saved_non_source_proof_equal=True if i < 8 else None, session_id="session-" + str(i),
            native_thread_sha256s=[str(i) * 64, "f" * 64]) for i, (row, cell) in enumerate(zip(rows, cells))],
        restored_cards=restored, administrative_unknown_admission=admission, adapter_dependencies=[adapter_ref],
        adapter_source=adapter_ref, read_evidence=[c._pin(origin / "cells.json")])
    write(origin / "fixture-replay.json", replay)
    kwargs = dict(decision_ref=c._pin(root / "authorization.json"), stop_ref=stop, absence_ref=absence, replay_adapter_ref=adapter_ref)
    return SimpleNamespace(root=root, origin=origin, rows=rows, config=config, cells=cells, bank=bank,
        kwargs=kwargs, replay=replay, replay_path=origin / "fixture-replay.json", epoch=epoch)


def checkpoint(f):
    value = c.build_checkpoint(f.origin, **f.kwargs)
    path = f.root / "checkpoint.json"; write(path, value)
    spec = SimpleNamespace(repo_id="pylint", qualification=False, metadata=lambda: f.config["repo_spec"])
    return c.load_checkpoint(path, c._pin(path)["sha256"], spec=spec, base_configuration={**f.config, "trial_identity": "new-trial"})


def test_genuine_pinned_replay_restores_only_four_cards_and_original11(fixture):
    cp = checkpoint(fixture)
    applied = c.apply_configuration({**fixture.config, "trial_identity": "new-trial"}, cp)
    assert applied["assignments"] == fixture.rows[9:] and len(applied["assignments"]) == 11
    assert applied["assignments"][0]["cell_id"] == "p05-memory-seq-6903"
    assert [r["position"] for r in applied["assignments"]] == [5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10]
    assert len(applied["initial_bank"]) == 4 and applied["historical_cards_allowed"] == c.HISTORY
    assert "restored_checkpoint" not in applied and applied["solver_seconds"] == 900
    output = fixture.root / "new-output"; output.mkdir()
    bank = cp.restore(output)
    assert len(bank) == 4 and not (output / "cells.json").exists() and not (output / "stage").exists()
    for row in bank:
        assert (output / row["memory_file"]).read_bytes() == c._verify(row["origin_card"])
        c.verify_restored_entry(output, {k: v for k, v in row.items() if k != "card"}, cp)
    with pytest.raises(FileExistsError):cp.restore(output)


@pytest.mark.parametrize("damage", ["failed_formal", "failed_eligible", "no_cleanup", "card_capture", "foreign_source", "input_hash", "source_bytes", "card_blob"])
def test_invalid_checkpoint_evidence_fails_closed(fixture, damage):
    f = fixture
    if damage in ("failed_formal", "failed_eligible", "input_hash"):
        d = deepcopy(f.replay)
        if damage == "failed_formal":d["records"][-1]["proof"].update(proof_valid=True, formal_evidence_valid=True, target_pass=False)
        elif damage == "failed_eligible":d["administrative_unknown_admission"]["eligible"] = False
        else:d["administrative_unknown_admission"]["role_inputs"][1]["effective_argument"]["input_sha256"] = "0" * 64
        write(f.replay_path, d)
    elif damage == "source_bytes":
        (f.origin / "source-archive/src/agent_memory_lab/synthetic.py").write_text("# drift\n")
    elif damage == "card_blob":
        (f.origin / f.bank[0]["memory_file"]).write_text("{}")
    else:
        cells = deepcopy(f.cells)
        if damage == "no_cleanup":cells[-1]["cleanup_proven"] = False
        elif damage == "card_capture":cells[1]["sequence_audit"]["capture_admitted"] = False
        else:cells[1]["arm"] = "none"
        write(f.origin / "cells.json", cells)
    with pytest.raises(ValueError):checkpoint(f)


def test_cached_certificate_rechecks_adapter_dependencies_and_evidence(fixture):
    cp = checkpoint(fixture)
    adapter = fixture.root / fixture.kwargs["replay_adapter_ref"]["path"]
    adapter.write_text(adapter.read_text() + "# changed\n")
    with pytest.raises(ValueError):cp.require_unchanged()


def test_new_trial_and_original_mechanism_are_mandatory(fixture):
    cp = checkpoint(fixture); spec = SimpleNamespace(repo_id="pylint", qualification=False, metadata=lambda: fixture.config["repo_spec"])
    for changed in ({"trial_identity": None}, {"solver_seconds": 901}, {"initial_bank": ["foreign"]}):
        with pytest.raises(ValueError):c.load_checkpoint(fixture.root / cp.pin["path"], cp.pin["sha256"],
            spec=spec, base_configuration={**fixture.config, "trial_identity": "new-trial", **changed})


@pytest.mark.parametrize("repo,q", [("pytest", False), ("pylint", True), ("qualification", True)])
def test_wrong_scope_rejects_before_file_reads(monkeypatch, repo, q):
    monkeypatch.setattr(c, "_pin", lambda *a: pytest.fail("wrong scope read evidence"))
    with pytest.raises(ValueError):c.load_checkpoint("unused", "a" * 64,
        spec=SimpleNamespace(repo_id=repo, qualification=q), base_configuration={"schema": "rsi-memory-v1.codex-multirepo-medium-sequence/v1"})


def test_legacy_protocol_source_is_byte_identical():
    assert hashlib.sha256(Path(legacy.__file__).read_bytes()).hexdigest() == "a09a9b1d649192e5919cc025730ddf6aad3f62434062643da4b85876ea739409"


def test_default_dispatch_is_exact_legacy_protocol_without_v2(monkeypatch):
    marker = object()
    monkeypatch.setattr(legacy, "checkpoint_for_config", lambda config, spec: marker)
    assert c.checkpoint_for_config({}, object()) is marker


def test_runner_explicit_kwargs_apply_v2_without_changing_full_default(monkeypatch, fixture):
    from tools.rsi_memory_study import run_multirepo_codex as runner
    cp = checkpoint(fixture)
    spec = SimpleNamespace(repo_id="pylint", qualification=False, catalog_mode="synthetic",
        task_ids=tuple("task-" + str(i) for i in range(1, 11)), scenario_id="synthetic-pylint",
        metadata=lambda: {"repo_id": "pylint"})
    binding = SimpleNamespace(metadata=lambda: {"image": "synthetic"})
    monkeypatch.setattr(runner, "validate_repo_spec", lambda s: None)
    monkeypatch.setattr(runner, "require_binding", lambda b, s: b)
    monkeypatch.setattr(runner, "assignments", lambda s: fixture.rows)
    observed = []
    def load(path, hashed, *, spec, base_configuration):
        observed.append((path, hashed, base_configuration))
        return cp
    monkeypatch.setattr(c, "load_checkpoint", load)
    default = runner.configuration(spec, binding, trial_identity="new-trial")
    applied = runner.configuration(spec, binding, trial_identity="new-trial",
        continuation_checkpoint_v2="checkpoint.json", continuation_checkpoint_v2_sha256="a" * 64)
    assert observed == [("checkpoint.json", "a" * 64, default)]
    assert default["initial_bank"] == [] and "restored_checkpoint_v2" not in default
    assert applied == c.apply_configuration(default, cp)
    with pytest.raises(ValueError, match="mutually exclusive"):
        runner.configuration(spec, binding, continuation_checkpoint="old.json",
            continuation_checkpoint_v2="new.json", trial_identity="new-trial")
