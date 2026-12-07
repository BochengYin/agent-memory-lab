"""Provider-free checks for the two untouched cells and the three-segment records."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tomllib
from types import SimpleNamespace

import pytest

from tools.personal_memory import mechanism_campaign_sixth_continuation as core
from tools.personal_memory import mechanism_campaign_sixth_continuation_reporting as reporting


@pytest.fixture(scope="module")
def actual_protected():
    # This verifies immutable saved artifacts, never opening a native or evaluator runtime.
    return core.protected_original()


def test_two_original_stops_cannot_change_the_four_remaining_stdin(actual_protected):
    original, rows = actual_protected
    assert tuple(row["cell_id"] for row in rows) == ("incumbent_none", "candidate_memory")
    assert all(row["target"] is row["regression"] is None and row["formal_attempts"] == 0 for row in rows)
    plan = core.expected_suffix_plan(original)
    assert plan["original_cell_rows"] == original["cells"][2:]
    assert plan["environment"] == original["environment"] and plan["qualified_equipment"] == core.EQUIPMENT
    assert [item["packet_bytes"] for item in plan["full_previews"]] == [0, 0, 3603, 3603]
    assert [item["role"] for item in plan["full_previews"]] == list(core.ROLES) * 2
    for item in plan["full_previews"]:
        preview = core.load(item["preview"])
        assert sha256(preview["input"].encode()).hexdigest() == item["effective_stdin_sha256"]
    changed = deepcopy(original)
    changed["cells"][2], changed["cells"][3] = changed["cells"][3], changed["cells"][2]
    with pytest.raises(ValueError, match="order"):
        core.expected_suffix_plan(changed)
    changed = deepcopy(original)
    changed["cells"][2]["role_prompt_refs"]["review"]["sha256"] = "0" * 64
    with pytest.raises(ValueError):
        core.verify_original_previews(changed)


def test_actual_freeze_extends_only_prior_sources_and_separately_bound_equipment(actual_protected):
    original, _ = actual_protected
    previous = core.load(core.E5_INPUTS["source_freeze"])
    freeze = core.expected_freeze(original)
    added = set(map(str, core.SOURCE_PATHS)) | core.EQUIPMENT_SOURCES.keys()
    assert set(freeze["paid_sources"]) - set(previous["paid_sources"]) == added
    assert {path: freeze["paid_sources"][path] for path in previous["paid_sources"]} == previous["paid_sources"]
    assert freeze["auxiliary_sources"] == previous["auxiliary_sources"]
    assert freeze["qualified_equipment"]["policy_source"]["path"] == core.POLICY_SOURCE
    for source, reference in freeze["source_archive"].items():
        assert Path(reference["path"]).name == Path(source).name
        assert reference["sha256"] == freeze["paid_sources"][source]
    assert len({Path(ref["path"]).name for ref in freeze["source_archive"].values()}) == len(freeze["paid_sources"])


def test_actual_prior_thread_rebuild_adds_only_the_second_protected_pair(actual_protected):
    _, rows = actual_protected
    earlier = core.fifth.prefix_threads()
    accounting = core.load(core.ENGINEERING)["actual_pre_E6_accounting"]
    after = core.bind_history_prefix(earlier, rows, accounting)
    assert len(earlier) == 482 and len(after) == 484
    assert after - earlier == core.first._threads(rows[1:])
    wrong = deepcopy(rows)
    wrong[1]["roles"]["review"]["thread_sha256s"] = rows[0]["roles"]["review"]["thread_sha256s"]
    with pytest.raises(ValueError, match="reused"):
        core.bind_history_prefix(earlier, wrong, accounting)
    with pytest.raises(ValueError, match="already been counted"):
        core.bind_history_prefix(earlier - core.first._threads(rows[:1]) | {"a" * 64, "b" * 64}, rows, accounting)
    core.check_capacity(398, 796, 2)
    with pytest.raises(ValueError, match="budget"):
        core.check_capacity(399, 796, 2)
    with pytest.raises(ValueError, match="budget"):
        core.check_capacity(398, 797, 2)


def _test_rows():
    rows = []
    for index, cell in enumerate(core.ORDER):
        protocol, arm = cell.split("_", 1)
        rows.append({"cell_id": cell, "protocol": protocol, "arm": arm, "formal_attempts": int(index >= 2),
                     "status": "scored" if index >= 2 else core.UNSCORED,
                     "target": True if index >= 2 else None, "regression": False if index >= 2 else None,
                     "credit_stop": False, "owned_absence_verified": index >= 2,
                     "roles": {role: {"stdin_submitted": True, "packet": {"memory_ids": ["unit-fixture"] if arm == "memory" else []}}
                               for role in core.ROLES},
                     "validation": {}})
    return rows


def _model_free_decision_stub(rows):
    return {"targets": {row["cell_id"]: row["target"] for row in rows},
            "all_four_T_known": False, "protocol_adoption": "inconclusive",
            "memory_benefit": "unknown", "regression_used_for_adoption": False, "production_promoted": False}


def test_even_two_new_target_passes_cannot_make_either_missing_contrast_known():
    rows = _test_rows()
    decision = core.protected_decision(rows, _model_free_decision_stub)
    assert decision["targets"]["candidate_memory"] is None and decision["memory_benefit"] == "unknown"
    for index in (0, 1):
        tampered = deepcopy(rows)
        tampered[index]["target"] = False
        with pytest.raises(ValueError, match="permanent unscored"):
            core.protected_decision(tampered, _model_free_decision_stub)
    with pytest.raises(ValueError, match="missing T"):
        core.protected_decision(rows, lambda result: {**_model_free_decision_stub(result), "protocol_adoption": "adopt_development_candidate"})


def test_three_segments_and_distinct_round_denominators_stay_separate():
    rows = _test_rows()
    decision = core.protected_decision(rows, _model_free_decision_stub)
    proof = SimpleNamespace(plan={"protocols": {"candidate": {"sha256": "candidate"}},
                                  "previous_completed": {"sha256": "prior"},
                                  "previous_external_closure": {"sha256": "prior-closure"}},
                            closed={"status": "verified_three_segment_round", "cells": rows, "decision": decision},
                            closed_ref={"sha256": "synthetic-stitch"}, closure_ref={"sha256": "synthetic-suffix"})
    segments = core.physical_segments(proof.closure_ref)
    assert [item["kind"] for item in segments] == ["stopped_unscored", "stopped_unscored", "verified_suffix"]
    assert segments[0]["closed"] == core.ORIGINAL_INPUTS["closed"] and segments[1]["closed"] == core.E5_INPUTS["closed"]
    report = reporting.qualified_round_row(proof, proposal={"rule_id": "unit", "dimension": "unit"},
                                            partial_validation=dict.fromkeys(core.HOLES, {}), segments=segments,
                                            role_equipment=dict.fromkeys(core.SUFFIX_ORDER, {}))
    assert report["formal_scored_cells"] == 2 and report["rule_T_benefit"] is None
    assert report["candidate_card_comparison"] == "missing"
    assert reporting.guard_slot_counts(core.PERMANENT_HOLES) == (6, 5)
    with pytest.raises(ValueError):
        reporting.guard_slot_counts([*core.PERMANENT_HOLES, core.PERMANENT_HOLES[-1]])


def test_actual_pre_e6_aggregate_keeps_unsettled_r50_out_of_all_known_denominator():
    summary = json.loads(reporting.aggregate()["report.json"])
    assert summary["independently_closed_rounds"] == 49
    assert summary["all_four_T_known_rounds"] == 45
    assert summary["permanent_unscored_guard_cells"] == 6
    assert summary["distinct_guard_affected_logical_rounds"] == 5
    assert summary["physical_started_cells_from_requests"] == 198
    assert summary["formal_scored_cells"] == 192
    assert summary["actual_native_roles_with_bound_retained_terminal"] == 396


def test_role_profile_preserves_old_values_and_denies_exact_peer(actual_protected):
    original, _ = actual_protected
    base = core.load(original["environment"])
    workspace = Path("/private/tmp/unit-public-tree")
    parent = Path("/private/tmp/unit-scratch")
    for role, peer in (("implementation", "review"), ("review", "implementation")):
        checker, native = core._exact_role_profile(base, workspace, parent / role, role)
        old = base["native_permission_options"][3]
        parsed = lambda value: tomllib.loads("filesystem=" + value.split("=", 1)[1])["filesystem"]
        assert native.startswith(old[:-1] + ", ")
        assert parsed(native) == {**parsed(old), core.EQUIPMENT["capsule_path"]: "read",
                                  str(parent / role): "write", str(parent / peer): "deny"}
        assert native in checker and checker[-2] == str(workspace)
        assert "permissions.rsi-public-repo.network.enabled=false" in checker


def test_actual_qualification_keeps_the_capsule_separate_from_adapter_evidence(actual_protected):
    original, _ = actual_protected
    extension = core.verify_equipment(original["environment"])
    assert set(extension) == {"schema", "base_environment_sha256", "capsule_path", "plugin_sha256", "startup_sha256"}
    assert extension["capsule_path"] == core.EQUIPMENT["capsule_path"]
    assert core.EQUIPMENT["policy_source"]["path"] == core.POLICY_SOURCE


def test_sidecars_check_plan_refs_against_actual_absolute_submissions():
    result = core.load(core.EQUIPMENT["qualification_result"])
    mediated = core.load(result["mediated"]["extension_environment_binding"])
    start = core.load(result["mediated"]["event_session_started"])
    base_ref = result["base_environment"]
    base = core.load(base_ref)
    delta = mediated["environment_delta"]
    scratch = Path(delta["AML_OWNED_PYTEST_SCRATCH"])
    workspace = Path(delta["AML_OWNED_PYTEST_WORKSPACE"])
    observed = {"workspace": str(workspace), "scratch": str(scratch), "role": "review",
                "scratch_identity": delta["AML_OWNED_PYTEST_SCRATCH_DEVINO"],
                "SDK_inner_shell_propagation_verified": False, "complete_unmediated_execution_coverage": "unknown"}
    # The two qualified scope observations are real. The native envelope here is deliberately a unit fixture.
    base_absolute = {**base_ref, "path": str(core.absolute(base_ref["path"]))}
    relative_extension = mediated["pytest_temp_extension"]
    extension_absolute = {**relative_extension, "path": str(core.absolute(relative_extension["path"]))}
    mediated = {**mediated, "base_environment": base_absolute, "pytest_temp_extension": extension_absolute}
    stanza, = [token for token in start["sandbox_prefix"] if token.startswith("permissions.rsi-public-repo.filesystem=")]
    native = {**mediated, "kind": "native_environment_submitted", "role_stdin_sha256": "unit-stdin",
              "original_transport_exit_code": 0, "filesystem_stanza_sha256": sha256(stanza.encode()).hexdigest()}
    values = {"base_ref": base_ref, "base": base, "role": "review", "scratch": scratch,
              "exposure": {"stdin_sha256": "unit-stdin"}, "terminal": {"stdin_sha256": "unit-stdin", "exit_code": 0}}
    core._validate_role_sidecars(native, mediated, start, observed, **values)
    with pytest.raises(ValueError, match="environment"):
        core._validate_role_sidecars({**native, "pytest_temp_extension": None}, mediated, start, observed, **values)
    with pytest.raises(ValueError, match="environment"):
        core._validate_role_sidecars(native, {**mediated, "pytest_temp_extension": relative_extension}, start, observed, **values)
    with pytest.raises(ValueError, match="SDK-internal"):
        core._validate_role_sidecars(native, mediated, start, {**observed, "SDK_inner_shell_propagation_verified": True}, **values)
    with pytest.raises(ValueError, match="submission"):
        core._validate_role_sidecars({**native, "filesystem_stanza_sha256": "wrong"}, mediated, start, observed, **values)


def _projected_tool_command(command, output, code=0):
    return {"events": [{"ordinal": 1, "kind": "command_execution", "event_type": "item.completed",
                       "command": command, "aggregated_output": output, "text_redacted": False, "exit_code": code}]}


def test_missing_receipt_or_plain_public_F_does_not_create_an_infrastructure_stop():
    manifest, scratch = {"runs": []}, Path("/private/tmp/unit-scratch/implementation")
    args = ([], scratch, "implementation", "/unit-python", set())
    for command, output, code in (
        ("python -c 'import pytest'", "", 0),
        ("python -m pytest --collect-only", "5 tests collected in 0.1s", 0),
        ("python -m pytest", "no tests ran in 0.1s", 5),
        ("python -m pytest", "1 failed in 0.1s", 1),
        ("python bad.py", "SyntaxError", 1),
    ):
        summary = core._check_public_routes(manifest, _projected_tool_command(command, output, code), *args)
        assert all(not row["positive_test_completion_observed"] for row in summary["observed_direct_pytest_commands"])
    observed = _projected_tool_command("python -I -m pytest", "1 passed in 0.1s")
    with pytest.raises(ValueError, match="opted out"):
        core._check_public_routes(manifest, observed, *args)
    ordinary = _projected_tool_command("python -m pytest", "1 passed in 0.1s")
    with pytest.raises(ValueError, match="lack scoped required isolation evidence"):
        core._check_public_routes(manifest, ordinary, *args)
    assert core._check_public_routes(manifest, {"events": []}, *args)["verified_mediated_positive_test_group_ids"] == []


def test_role_observation_hold_keeps_original_terminal_once(monkeypatch, tmp_path):
    owner = tmp_path.resolve()
    monkeypatch.setattr(core.first, "ROOT", owner)
    binding = SimpleNamespace(evidence_root=owner / "validation")
    terminal = {"role": "implementation", "exit_code": 0, "completed": True, "thread_sha256s": ["fixture"]}

    def reject(*args):
        raise ValueError("actual isolation discrepancy from unit fixture")

    monkeypatch.setattr(core, "_save_route_observations", reject)
    with pytest.raises(ValueError, match="isolation discrepancy"):
        core._observe_or_retain_terminal(binding, owner, "implementation", terminal, {}, {})
    receipt = owner / "implementation.json"
    original = receipt.read_bytes()
    assert json.loads(original) == terminal
    with pytest.raises(FileExistsError):
        core._observe_or_retain_terminal(binding, owner, "implementation", {**terminal, "completed": False}, {}, {})
    assert receipt.read_bytes() == original
