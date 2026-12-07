"""Prospective launch guards must fail before any provider process is started."""
import importlib.util
import json
from pathlib import Path
import sys

import pytest


LAUNCHER = Path(__file__).resolve().parents[2] / (
    "experiment_plans/rsi-memory-v1/codex-public-challenges-v1-development-20261113-001/campaign_stage.py")


@pytest.fixture(autouse=True, params=("001", "002", "003", "lessons-001", "writeback-v3", "writeback-v4"))
def campaign_implementation_version(request, monkeypatch):
    directory = ({"lessons-001": "codex-lessons-public-challenges-v1-development-20261113-001",
                  "writeback-v3": "memory-writeback-v3-development-20261114-001",
                  "writeback-v4": "memory-writeback-v4-development-20261114-001"}.get(request.param)
                 or "codex-public-challenges-v1-development-20261113-" + request.param)
    relative = "experiment_plans/rsi-memory-v1/" + directory + "/campaign_stage.py"
    monkeypatch.setitem(globals(), "LAUNCHER", Path(__file__).resolve().parents[2] / relative)


def _campaign(tmp_path, monkeypatch, *, qualification_count=1, omit_auditor=False):
    spec = importlib.util.spec_from_file_location("public_challenge_campaign_test", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    relative_launcher = "plan/campaign_stage.py"
    copied = tmp_path / relative_launcher
    copied.parent.mkdir()
    copied.write_bytes(LAUNCHER.read_bytes())
    monkeypatch.setattr(module, "__file__", str(copied))

    def put(relative, value):
        path = tmp_path / relative; path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, sort_keys=True) + "\n")
        return {"path": relative, "sha256": module.sha(path)}

    protocol = {"cohort_id": module.COHORT, "held_out_admitted": False,
        "phase_counts": {**module.PHASE_COUNTS, "qualification": qualification_count},
        "agent_workflow": {"workflow_id": getattr(module, "WORKFLOW_ID", "source-only"), "sha256": "a" * 64},
        "control_agent_policy": {"policy_id": "fixture"},
        "control_none_prompt_rendering": {"rendering_id": "fixture"}}
    lock = put("plan/solver-lock.json", {"immutable_fixture": True})
    config = {"schema": "rsi-memory-v1.stage-config/v1", "stage": "stage2-fixture",
        "output": module.CAMPAIGN + "/qualification-001", "native_client": "codex01591-none-v1",
        "profile_id": "codex-sol61-medium-cli01591", "source_seconds": 900, "reader_seconds": 900,
        "idle_seconds": 800, "evaluation_seconds": 120, "source_attempts": 2,
        "native_client_solver_lock": lock, "agent_workflow": protocol["agent_workflow"],
        "cells": [{"cell_id": "qualification-r1", "scenario_id": "memory-probe-synthetic-v2",
            "task_id": "numeric-unrelated", "role": "calibration", "arm": "none"}]}
    if getattr(module, "WORKFLOW_ID", None) == "codex-lessons-public-challenges-v1":
        protocol["workflow_contexts"] = {"qualification": {"mode": "none"}}
        config["workflow_context"] = {"mode": "none"}
    if hasattr(module, "STRATEGY_ID"):
        protocol.pop("agent_workflow")
        protocol.update(capture_strategy={"strategy_id": module.STRATEGY_ID}, capture_seconds=90)
        pool = put("plan/source-pool.json", {"fixture": "source-pool"})
        protocol["source_pool"] = pool
        config.pop("agent_workflow")
        config.update(profile_id="codex-sol61-medium-memory-v2", native_client="codex01591-memory-v2",
            capture_format="transferable-lesson-v2", capture_strategy=module.STRATEGY_ID, source_attempts=1,
            declared_edges=pool)
        config["cells"][0].update(role="source", arm="source", task_id="numeric-source-v1")
    config_ref = put("plan/qualification-001.json", config)
    protocol['configs'] = {'qualification': config_ref}
    protocol_ref = put("plan/protocol.json", protocol)
    close = put("plan/close.py", {"fixture": "close"})
    observer = put("plan/observer.py", {"fixture": "observer"})
    validation = put("artifacts/validation.json", {"fixture": "validation"})
    refs = [protocol_ref, lock, config_ref, close, observer, validation,
        {"path": relative_launcher, "sha256": module.sha(copied)}]
    if hasattr(module, "STRATEGY_ID"):
        refs.append(pool)
    for name in sorted(module.REQUIRED_CODE):
        refs.append(put(name, {'fixture_source': name}))
    if not omit_auditor:
        for name in sorted(module.REQUIRED_AUDITOR):
            refs.append(put(name, {'fixture_auditor': name}))
    inventory_ref = put("artifacts/code-inventory.json", module.code_inventory())
    refs.append(inventory_ref)
    for index in range(100):
        refs.append(put("source/%03d.json" % index, {"entry": index}))
    pins = {ref["path"]: ref["sha256"] for ref in refs}
    pins_ref = put("artifacts/source-pins.json", pins)
    freeze_ref = put("artifacts/code-freeze.json", {
        "schema": "rsi-memory-v1.public-challenge-code-freeze/v1", "status": "FROZEN",
        "cohort_id": module.COHORT, "source_pins": pins_ref,
        "source_pins_canonical_sha256": module.canonical(pins), "code_inventory": inventory_ref})
    pre = {"schema": "rsi-memory-v1.public-challenge-preflight/v1", "status": "FROZEN_READY",
        "cohort_id": module.COHORT, "phase": "qualification", "held_out_admitted": False,
        "source_pins": pins_ref, "source_pins_canonical_sha256": module.canonical(pins),
        "launcher": refs[6], "protocol": protocol_ref, "config": config_ref,
        "close_reader": close, "observer": observer, "offline_validation": validation,
        "code_inventory": inventory_ref,
        "code_freeze": freeze_ref,
        "prerequisites": {}}
    pre_ref = put("artifacts/preflight.json", pre)
    return module, pre_ref, pre, put


def test_verify_only_is_read_only_and_cannot_start_processes(tmp_path, monkeypatch, capsys):
    module, ref, _, _ = _campaign(tmp_path, monkeypatch)
    before = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: pytest.fail("verify-only spawned a process"))
    monkeypatch.setattr("sys.argv", ["campaign_stage.py", "--preflight", ref["path"], "--sha256", ref["sha256"], "--verify-only"])
    module.main()
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "VERIFIED_ONLY" and result["processes_started"] == result["files_created"] == 0
    assert before == {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_changed_source_is_rejected_before_reservation(tmp_path, monkeypatch):
    module, ref, _, _ = _campaign(tmp_path, monkeypatch)
    (tmp_path / "source/000.json").write_text("changed")
    with pytest.raises(ValueError, match="frozen source changed"):
        module.verify(ref)
    assert not (tmp_path / module.CAMPAIGN / "launch-records").exists()


def test_existing_reservation_prevents_a_replacement(tmp_path, monkeypatch):
    module, ref, _, _ = _campaign(tmp_path, monkeypatch)
    record_dir = tmp_path / module.CAMPAIGN / "launch-records/qualification-001"
    record_dir.mkdir(parents=True)
    with pytest.raises(ValueError, match="already reserved"):
        module.verify(ref)


def test_missing_candidate_prerequisite_cannot_be_hidden_by_frozen_flag(tmp_path, monkeypatch):
    module, _, pre, put = _campaign(tmp_path, monkeypatch)
    # This is a guard test, not a valid candidate config: the earlier fixed
    # assignment count or the explicit prerequisite check must reject it.
    pre["phase"] = "source" if hasattr(module, "STRATEGY_ID") else "candidate"
    ref = put("artifacts/candidate-preflight.json", pre)
    with pytest.raises(ValueError):
        module.verify(ref)
    assert not (tmp_path / module.CAMPAIGN / "launch-records").exists()


def test_wrong_preflight_hash_never_reaches_launch(tmp_path, monkeypatch):
    module, ref, _, _ = _campaign(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="referenced bytes changed"):
        module.verify({**ref, "sha256": "0" * 64})


def test_boolean_cannot_stand_in_for_registered_qualification_count(tmp_path, monkeypatch):
    module, ref, _, _ = _campaign(tmp_path, monkeypatch, qualification_count=True)
    with pytest.raises(ValueError, match="protocol changed scope"):
        module.verify(ref)


def test_first_auditor_cannot_be_omitted_from_frozen_inventory(tmp_path, monkeypatch):
    module, ref, _, _ = _campaign(tmp_path, monkeypatch, omit_auditor=True)
    with pytest.raises(ValueError, match="FIRST audit source or metadata not frozen"):
        module.verify(ref)


def _closed_fixture(tmp_path, monkeypatch):
    module, pre_ref, pre, put = _campaign(tmp_path, monkeypatch)
    monkeypatch.setitem(sys.modules, "campaign_stage", module)
    spec = importlib.util.spec_from_file_location("public_challenge_close_test", LAUNCHER.with_name("close_stage.py"))
    close = importlib.util.module_from_spec(spec); spec.loader.exec_module(close)
    monkeypatch.setattr(close, "__file__", str(tmp_path / "plan/close.py"))
    config = json.loads((tmp_path / pre['config']['path']).read_text())
    output = tmp_path / config['output']; output.mkdir(parents=True)
    record = module.CAMPAIGN + '/launch-records/qualification-001'
    reservation = put(record + '/reservation.json', {'reserved': True})
    launch = {'schema': 'rsi-memory-v1.public-challenge-stage-launch/v1', 'status': 'STARTED',
        'cohort_id': module.COHORT, 'phase': 'qualification', 'replacement_or_retry': False,
        'preflight': pre_ref, 'config': pre['config'], 'stage_root': config['output'],
        'reservation_sha256': reservation['sha256'], 'worker_pid': 100, 'keepawake_pid': 101,
        'observer_pid': 102}
    launch_ref = put(record + '/started.json', launch)
    cells = [{'cell_id': 'qualification-r1', 'stage': config['stage'], 'status': 'completed',
        'run_id': 'mp2-' + 'a' * 10 + '-' + 'b' * 12}]
    put(config['output'] + '/cells.json', cells)
    terminal = {'status': 'finished', 'recorded_cells': 1, 'completed_cells': 1}
    put(config['output'] + '/terminal.json', terminal)
    monkeypatch.setattr(close, 'query', lambda *a, **k: pytest.fail('unsafe metadata reached resource queries'))
    monkeypatch.setattr(sys, 'argv', ['close_stage.py', '--launch', launch_ref['path'], '--sha256', launch_ref['sha256']])
    return close, config, terminal, put


@pytest.mark.parametrize('field', ['recorded_cells', 'completed_cells'])
def test_close_rejects_boolean_terminal_counters_before_query(tmp_path, monkeypatch, field):
    close, config, terminal, put = _closed_fixture(tmp_path, monkeypatch)
    terminal[field] = True
    put(config['output'] + '/terminal.json', terminal)
    with pytest.raises(ValueError):
        close.main()


@pytest.mark.parametrize('leaf', ['terminal.json', 'cells.json'])
def test_close_rejects_leaf_symlinks_before_read_or_query(tmp_path, monkeypatch, leaf):
    close, config, _, _ = _closed_fixture(tmp_path, monkeypatch)
    target = tmp_path / config['output'] / leaf
    original = target.read_bytes(); target.unlink()
    other = tmp_path / ('other-' + leaf); other.write_bytes(original); target.symlink_to(other)
    with pytest.raises(ValueError, match='symlink'):
        close.main()
