"""Provider-free Astropy suffix routing, absent proof and two-card restoration."""
from copy import deepcopy
from dataclasses import replace
import hashlib
from uuid import UUID
from types import SimpleNamespace
import pytest
from tools.rsi_memory_study import codex_continuation as legacy
from tools.rsi_memory_study import codex_continuation_v3 as v3
from tools.rsi_memory_study import codex_continuation_v4 as c
from tools.rsi_memory_study import run_five_repo
from tests.unit.test_rsi_codex_continuation_v2 import write, synthetic_only
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import write_transferable_memory_card
from test_memory_probe_memory_v2 import card


def test_v4_foreign_provider_rejects_before_checkpoint_read(monkeypatch):
    monkeypatch.setattr(run_five_repo, "load_extension", lambda *args: None)
    monkeypatch.setattr(run_five_repo, "repo_spec", lambda *args: SimpleNamespace())
    with pytest.raises(ValueError, match="v4 checkpoint"):
        run_five_repo.prepare("claude", "astropy", "unused", "a" * 64,
            continuation_checkpoint_v4="unused", continuation_checkpoint_v4_sha256="b" * 64)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(c, "ROOT", root)
    monkeypatch.setattr(v3, "ROOT", root)
    c._CACHE.clear()
    origin = root / c.ORIGIN
    origin.mkdir(parents=True)
    raw = b"# synthetic archived source\n"
    archived = origin / "source-archive/src/agent_memory_lab/synthetic.py"
    archived.parent.mkdir(parents=True)
    archived.write_bytes(raw)
    pins = {"src/agent_memory_lab/synthetic.py": hashlib.sha256(raw).hexdigest()}
    epoch = c.canonical(pins)
    monkeypatch.setattr(c, "SOURCE_COUNT", 1)
    monkeypatch.setattr(c, "ORIGIN_EPOCH", epoch)
    rows = []
    for position in range(1, 11):
        task = {1: "seq-13453", 2: "seq-13977", 3: "seq-14182"}.get(position, "synthetic-" + str(position))
        for arm in (("none", "memory") if position % 2 else ("memory", "none")):
            rows.append(dict(cell_id=f"p{position:02}-{arm}-{task}", task_id=task, scenario_id="synthetic-astropy",
                position=position, arm=arm, role="source" if arm == "memory" else "target",
                repetition=1, family="synthetic", dataset="development"))
    config = dict(schema="rsi-memory-v1.codex-multirepo-medium-sequence/v1", repo_spec={"repo_id": "astropy"},
        assignments=rows, initial_bank=[], historical_cards_allowed=False, solver_seconds=900, trial_identity="old-trial",
        scope="one complete initial sequence per arm; no stable rate or equal-total-cost claim")
    cells, bank = [], []
    for i, row in enumerate(rows[:5]):
        formal = i < 4
        cell = {**row, "run_id": "run-" + str(i), "stage": "stage",
            "status": "completed" if formal else "infrastructure_failed", "cleanup_proven": True,
            "target_pass": True if formal else None, "regression_pass": True if formal else None,
            "memory_admitted": row["arm"] == "memory" if formal else None,
            "memory_written": row["arm"] == "memory" if formal else None}
        if formal:
            cell["sequence_audit"] = dict(proof_valid=True, formal_evidence_valid=True,
                target_pass=True, regression_pass=True, capture_admitted=row["arm"] == "memory")
        if row["arm"] == "memory":
            value = replace(card(), memory_id="own-" + str(row["position"]), source_task_id=row["task_id"])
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
    write(origin / "sequence-seal.json", dict(config=config, config_sha256=c.canonical(config),
        source_pins=pins, source_pins_sha256=epoch))
    write(origin / "cells.json", cells)
    write(origin / "bank.json", {"entries": bank})
    for name in ("expected-task-semantics.json", "scope-extension-manifest.json", "codex-task-environment-admission.json"):
        write(origin / name, {})
    write(root / "origin-plan.json", {"jobs": [{"output": c.ORIGIN, "configuration": config}]})
    for name in ("stop.json", "absence.json", "user-approval.json"):
        write(root / name, {})
    stop, absence = c._pin(root / "stop.json"), c._pin(root / "absence.json")
    admission = dict(schema="rsi-memory-v1.native-cli-unknown-admission/v1", cell_id="p03-none-seq-14182", eligible=True,
        formal_verdict_preserved_null=True, reason="provider_capacity_native_failure", native_completion_proven=False,
        input_integrity_proven=True, streams_grants_and_independent_cleanup_proven=True,
        known_blocking_disqualifier_observed=False, no_retry_or_memory_write=True, actual_native_exit_codes=[0, 1],
        stop_failure=stop, owned_absence=absence, authorization=c._pin(root / "user-approval.json"),
        role_inputs=[dict(role=role, input_sha256="d" * 64, input_bytes=20,
            paired_sdk_effective_inputs_equal=True, native_session_first_exec=True, native_exit_code=exit_code)
            for role, exit_code in (("implementation", 0), ("review", 1))])
    write(root / "admission.json", admission)
    anchors = dict(output=c.ORIGIN, cells=c._pin(origin / "cells.json"), bank=c._pin(origin / "bank.json"),
        sequence_seal=c._pin(origin / "sequence-seal.json"),
        own_card_blob_refs=[c._pin(origin / item["memory_file"]) for item in bank])
    write(root / "prefix.json", {"codex_astropy_origin": anchors})
    auth = dict(schema="nine-repo.safe-cli-unscored-suffix-authorization/v1", execution_authorized=True,
        retry_started_primary_cells=False, native_cli_failure_unknown_continue=True, provider="codex", repo_id="astropy",
        protected_assignment_count=5, remaining_assignment_count=15, restored_bank_count=2,
        references={"origin_failure_closure": stop, "origin_owned_absence": absence,
            "origin_plan": c._pin(root / "origin-plan.json"), "origin_prefix": c._pin(root / "prefix.json"),
            "native_cli_unknown_admission": c._pin(root / "admission.json"),
            "standing_user_cli_authorization": c._pin(root / "user-approval.json")},
        failure_disposition=dict(cell_id="p03-none-seq-14182", T=None, R=None, formal_evidence_valid=False,
            original_proof_absent=True, retry=False, card_written=False))
    write(root / "authorization.json", auth)
    adapter = root / "artifacts/rsi-memory-v1/adapter.py"
    adapter.parent.mkdir(parents=True, exist_ok=True)
    adapter.write_text("import json\ndef replay_prefix(origin_output, *, fresh=True):\n assert fresh is True\n return json.loads((origin_output/'fixture-replay.json').read_bytes())\n")
    adapter_ref = c._pin(adapter)
    restored = [{**item, "origin_card": c._pin(origin / item["memory_file"]),
        "restored_memory_file": "restored-memory/" + item["source_cell_id"] + ".json"} for item in bank]
    replay = dict(schema=c.REPLAY_SCHEMA, proof_valid=True, issues=[], origin_output=c.ORIGIN, source_epoch_sha256=epoch,
        model_calls=0, guard_denied_attempts={"unselected_scenario_io": 0, "process_or_socket": 0},
        historical_dependency_reproduction_complete=False, archive_source_count=1, archive_source_pins=pins,
        source_archive=c.ORIGIN + "/source-archive",
        loaded_archived_modules=[dict(module="agent_memory_lab.synthetic", source=c._pin(archived))], auxiliary_dependencies=[],
        records=[dict(assignment=row, run_id=cell["run_id"], cleanup_proven=True,
            proof=cell.get("sequence_audit", dict(proof_valid=False, formal_evidence_valid=False, target_pass=None, regression_pass=None)),
            saved_non_source_proof_equal=True if i < 4 else None,
            **({"original_proof_absent": True} if i == 4 else {}),
            session_id=str(UUID(int=i + 1, version=4)), native_thread_sha256s=[str(i) * 64, str(i + 5) * 64])
            for i, (row, cell) in enumerate(zip(rows, cells))], restored_cards=restored,
        administrative_unknown_admission=admission, adapter_dependencies=[adapter_ref], adapter_source=adapter_ref,
        read_evidence=[c._pin(origin / "cells.json")])
    replay_path = origin / "fixture-replay.json"
    write(replay_path, replay)
    return SimpleNamespace(root=root, origin=origin, config=config, rows=rows, cells=cells, bank=bank,
        replay=replay, replay_path=replay_path, auth=auth, anchors=anchors,
        kwargs=dict(decision_ref=c._pin(root / "authorization.json"), stop_ref=stop, absence_ref=absence,
            replay_adapter_ref=adapter_ref))


def checkpoint(f):
    value = c.build_checkpoint(f.origin, **f.kwargs)
    path = f.root / "checkpoint.json"
    write(path, value)
    spec = SimpleNamespace(repo_id="astropy", qualification=False, metadata=lambda: f.config["repo_spec"])
    return c.load_checkpoint(path, c._pin(path)["sha256"], spec=spec,
        base_configuration={**f.config, "trial_identity": "new-trial"})


def test_only_two_own_cards_and_unstarted15_are_restored(fixture):
    f = fixture
    cp = checkpoint(f)
    applied = c.apply_configuration({**f.config, "trial_identity": "new-trial"}, cp)
    assert applied["assignments"] == f.rows[5:]
    assert applied["assignments"][0]["cell_id"] == "p03-memory-seq-14182"
    assert {arm: sum(row["arm"] == arm for row in applied["assignments"]) for arm in ("memory", "none")} == {"memory": 8, "none": 7}
    assert applied["restored_checkpoint_v4"]["restored_bank_count"] == len(applied["initial_bank"]) == 2
    assert applied["historical_cards_allowed"] == c.HISTORY and applied["solver_seconds"] == 900
    assert not any(key in applied for key in ("restored_checkpoint", "restored_checkpoint_v2", "restored_checkpoint_v3"))
    output = f.root / "new-output"
    output.mkdir()
    bank = cp.restore(output)
    assert len(bank) == 2 and not (output / "cells.json").exists() and not (output / "stage").exists()
    for row in bank:
        c.verify_restored_entry(output, {k: v for k, v in row.items() if k != "card"}, cp)
    assert "sequence_audit" not in f.cells[-1]
    assert f.cells[-1]["memory_admitted"] is f.cells[-1]["memory_written"] is None
    with pytest.raises(FileExistsError):
        cp.restore(output)


@pytest.mark.parametrize("damage", ["fabricated_saved_proof", "failed_formal", "admission", "input_hash", "foreign_card", "no_cleanup", "source_bytes", "card_blob", "rawcells"])
def test_invalid_replay_or_raw_origin_fails_closed(fixture, damage):
    f = fixture
    value = deepcopy(f.replay)
    if damage == "fabricated_saved_proof":
        value["records"][-1]["saved_non_source_proof_equal"] = True
    elif damage == "failed_formal":
        value["records"][-1]["proof"].update(proof_valid=True, formal_evidence_valid=True, target_pass=False)
    elif damage == "admission":
        value["administrative_unknown_admission"]["eligible"] = False
    elif damage == "input_hash":
        value["administrative_unknown_admission"]["role_inputs"][1]["input_sha256"] = "0" * 64
    elif damage == "foreign_card":
        value["restored_cards"][0]["source_run_id"] = "foreign-run"
    elif damage == "no_cleanup":
        value["records"][-1]["cleanup_proven"] = False
    elif damage == "source_bytes":
        (f.origin / "source-archive/src/agent_memory_lab/synthetic.py").write_text("# drift\n")
    elif damage == "card_blob":
        (f.origin / f.bank[0]["memory_file"]).write_text("{}")
    else:
        cells = deepcopy(f.cells)
        cells[-1]["sequence_audit"] = {"proof_valid": False}
        write(f.origin / "cells.json", cells)
    write(f.replay_path, value)
    with pytest.raises(ValueError):
        checkpoint(f)


def test_approved_anchor_path_cannot_redirect_even_to_equal_bytes(fixture):
    f = fixture
    replacement = f.root / "foreign-cells.json"
    replacement.write_bytes((f.origin / "cells.json").read_bytes())
    prefix = {"codex_astropy_origin": {**f.anchors, "cells": c._pin(replacement)}}
    write(f.root / "prefix.json", prefix)
    auth = deepcopy(f.auth)
    auth["references"]["origin_prefix"] = c._pin(f.root / "prefix.json")
    write(f.root / "authorization.json", auth)
    f.kwargs["decision_ref"] = c._pin(f.root / "authorization.json")
    with pytest.raises(ValueError, match="anchor path"):
        checkpoint(f)


@pytest.mark.parametrize("changed", [{"trial_identity": None}, {"trial_identity": "old-trial"}, {"solver_seconds": 901}, {"initial_bank": ["foreign"]}])
def test_fresh_trial_and_original_mechanism_are_mandatory(fixture, changed):
    cp = checkpoint(fixture)
    with pytest.raises(ValueError):
        c.load_checkpoint(fixture.root / cp.pin["path"], cp.pin["sha256"],
            spec=SimpleNamespace(repo_id="astropy", qualification=False, metadata=lambda: fixture.config["repo_spec"]),
            base_configuration={**fixture.config, "trial_identity": "new-trial", **changed})


def test_cached_replay_rechecks_adapter_bytes(fixture):
    cp = checkpoint(fixture)
    path = fixture.root / fixture.kwargs["replay_adapter_ref"]["path"]
    path.write_text(path.read_text() + "# drift\n")
    with pytest.raises(ValueError):
        cp.require_unchanged()


@pytest.mark.parametrize("repo,qualification", [("matplotlib", False), ("pylint", False), ("astropy", True)])
def test_foreign_repo_or_qualification_cannot_read_checkpoint(monkeypatch, repo, qualification):
    monkeypatch.setattr(c, "_pin", lambda *args: pytest.fail("foreign scope read a checkpoint"))
    with pytest.raises(ValueError, match="v4 checkpoint"):
        c.load_checkpoint("unused", "a" * 64, spec=SimpleNamespace(repo_id=repo, qualification=qualification),
            base_configuration={"schema": "rsi-memory-v1.codex-multirepo-medium-sequence/v1"})


def test_qualification_cannot_import_a_v4_bank(tmp_path, monkeypatch):
    from tools.rsi_memory_study import run_multirepo_codex as runner
    from test_rsi_multirepo_codex_runner import qfixture
    proof, config, pins, _ = qfixture(tmp_path, monkeypatch)
    config["trial_identity"] = "fresh-v4-trial"
    import json
    seal_path = proof.parent / "sequence-seal.json"
    seal = json.loads(seal_path.read_bytes())
    seal["config"].update(trial_identity="fresh-v4-trial", restored_checkpoint_v4={"manifest": "foreign"})
    write(seal_path, seal)
    with pytest.raises(ValueError, match="trial identity"):
        runner.require_qualification(proof, config, pins)


def test_default_dispatch_preserves_all_legacy_protocols(monkeypatch):
    marker = object()
    monkeypatch.setattr(v3, "checkpoint_for_config", lambda config, spec: marker)
    assert c.checkpoint_for_config({}, object()) is marker


def test_runner_routes_v4_explicitly_and_preserves_default20(monkeypatch, fixture):
    from tools.rsi_memory_study import run_multirepo_codex as runner
    cp = checkpoint(fixture)
    spec = SimpleNamespace(repo_id="astropy", qualification=False, catalog_mode="synthetic",
        task_ids=tuple(row["task_id"] for row in fixture.rows[::2]), metadata=lambda: {"repo_id": "astropy"})
    binding = SimpleNamespace(metadata=lambda: {"image": "synthetic"})
    monkeypatch.setattr(runner, "validate_repo_spec", lambda spec: None)
    monkeypatch.setattr(runner, "require_binding", lambda binding, spec: binding)
    monkeypatch.setattr(runner, "assignments", lambda spec: fixture.rows)
    calls = []
    def load(path, hashed, *, spec, base_configuration):
        calls.append((path, hashed, base_configuration))
        return cp
    monkeypatch.setattr(c, "load_checkpoint", load)
    default = runner.configuration(spec, binding, trial_identity="new-trial")
    applied = runner.configuration(spec, binding, trial_identity="new-trial",
        continuation_checkpoint_v4="checkpoint.json", continuation_checkpoint_v4_sha256="a" * 64)
    assert calls == [("checkpoint.json", "a" * 64, default)]
    assert default["initial_bank"] == [] and len(default["assignments"]) == 20
    assert applied == c.apply_configuration(default, cp)
    with pytest.raises(ValueError, match="mutually exclusive"):
        runner.configuration(spec, binding, continuation_checkpoint_v3="old.json", continuation_checkpoint_v4="new.json")


@pytest.mark.parametrize("damage", [None, "protected_session", "protected_failed_thread", "none_bank"])
def test_current_sequence_audit_keeps_odd_cover_bank_and_all_protected_identities(fixture, monkeypatch, damage):
    from tools.rsi_memory_study import multirepo_codex_audit as audit, multirepo_inventory as inventory
    f = fixture
    cp = checkpoint(f)
    output = f.root / "current-suffix"
    output.mkdir()
    entries = [{k: v for k, v in item.items() if k != "card"} for item in cp.restore(output)]
    rows = cp.document["assignments"]
    metadata = {"repo_id": "astropy", "task_ids": [row["task_id"] for row in f.rows[::2]]}
    spec = SimpleNamespace(metadata=lambda: metadata)
    config = c.apply_configuration({**f.config, "trial_identity": "new-trial"}, cp)
    monkeypatch.setattr(inventory, "validate_repo_spec", lambda spec: None)
    monkeypatch.setattr(audit, "_frozen_checks", lambda *args: ({"config": config}, {"synthetic_source": True}))
    monkeypatch.setattr(c, "checkpoint_for_config", lambda *args: cp)
    monkeypatch.setattr(audit, "audit_cell", lambda output, assignment, source, *args: deepcopy(source["sequence_audit"]))
    cells, reports = [], []
    for i, row in enumerate(rows):
        proof = dict(schema=audit.SCHEMA, proof_valid=True, formal_evidence_valid=True, target_pass=False,
            regression_pass=False, target_success=False, joint_success=False, capture_admitted=False)
        before = entries if row["arm"] == "memory" else []
        if damage == "none_bank" and row["arm"] == "none":
            before = entries
        cell = {**row, "stage": "stage", "run_id": "new-run-" + str(i), "sequence_audit": proof,
            "memory_admitted": False, "bank_before_sha256": c.canonical(before), "bank_size_before": len(before),
            "bank_after_sha256": c.canonical(before), "bank_size_after": len(before)}
        cells.append(cell)
        reports.append({**cell, **{key: proof[key] for key in ("formal_evidence_valid", "target_pass", "regression_pass", "target_success", "joint_success")}})
        session = cp.replay["records"][-1]["session_id"] if damage == "protected_session" and i == 0 else str(UUID(int=i + 100, version=4))
        threads = [hashlib.sha256(f"new-{i}-{j}".encode()).hexdigest() for j in range(2)]
        if damage == "protected_failed_thread" and i == 0:
            threads[0] = cp.replay["records"][-1]["native_thread_sha256s"][0]
        write(output / "stage/work" / row["cell_id"] / "telemetry.json", dict(session_id=session,
            agent_workflow={"observed_receipt": {"stages": [{"native_process": {"codex_medium_sequence_native": {"native_thread_sha256": thread}}} for thread in threads]}}))
        write(output / "stage/selections" / (row["cell_id"] + ".json"), {"bank_before": before})
    write(output / "cells.json", cells)
    write(output / "bank.json", dict(repo_spec=metadata, arm="memory", entries=entries))
    write(output / "sequence-closed.json", dict(status="COMPLETED", completed_cells=15, expected_cells=15,
        cells_sha256=c._pin(output / "cells.json")["sha256"], bank_sha256=c._pin(output / "bank.json")["sha256"]))
    result = audit.audit_sequence(output, rows, reports, spec)
    assert result["proof_valid"] is (damage is None), result
    assert result["registered_cells"] == 15 and result["registered_segment_tasks_per_arm"] is None
    assert result["registered_segment_cells_per_arm"] == {"memory": 8, "none": 7}
    assert result["restored_checkpoint_v4"] == cp.metadata()
