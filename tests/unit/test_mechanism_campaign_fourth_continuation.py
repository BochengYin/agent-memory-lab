"""Provider-free guards for the exact stopped R42 continuation scope.

Positive production references here are closed, existing typed metadata. All
tampered sources, leases, and receipts are fixture bytes in pytest's temporary
directory or copies in memory. A synthetic routing fixture never authorizes a
real admission or supplies a successful future suffix.
"""
from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


PROJECT = Path(__file__).resolve().parents[2]
CAMPAIGN = Path("artifacts/memory-rule-search/mechanism-rsi-until-tgain-or-100-20261128-001")
ROUND_42 = CAMPAIGN / "rounds/round-042"
ORIGINAL = ROUND_42 / "execution-001"
ORDER = ("incumbent_none", "candidate_memory", "candidate_none", "incumbent_memory")
HOLE = ORDER[2]
LAST = ORDER[3]
ROLES = ("implementation", "review")
UNSCORED = "unscored_source_guard_unknown"
DECISION_SHA = "ef31af6f939e741f40c58a5fd630b4a5c8c05cb50fc1ee9ed5bddc5e8982c065"
PREPARE_SHA = "434986efc23db15fc7508032d1456da9e579837a2a16d00fab05b7e5fa67c019"
DIAGNOSIS_SHA = "8f948bb4f0fc5b9eb5bdf16b2f7150c31d452a6008bc9eea8b2b039eead277f7"
OWNED_SHA = "a1d90e045a5ad30a54b2a4543f21457a62896b5ec8a577cefe2e47e392f80ec7"
STOP_SHA = "7ba6a07611ce969c3a9189de07b30102f018e9a92ee6f8b1f20b71826ada4b87"
SCIENCE_SHA = "b0ce4bba77ea162ccd51e56905e761fc051fc57417660044b7456474438f0524"
SCIENCE_READBACK_SHA = "b94d641f0af87938599294fbba265a8e45a5cf7f8c2bd13ccaeb751a790541fd"


def forbidden_native(*args, **kwargs):
    raise AssertionError("this unit test reached a native, evaluator, or resource operation")


def thread(number):
    return sha256(f"synthetic E4 role thread {number}".encode()).hexdigest()


def existing_json(path, digest):
    data = (PROJECT / path).read_bytes()
    assert sha256(data).hexdigest() == digest
    return json.loads(data)


@dataclass
class RawStore:
    root: Path

    def put_bytes(self, path, raw):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return {"path": target.relative_to(self.root).as_posix(), "sha256": sha256(raw).hexdigest()}

    def put_json(self, path, document):
        return self.put_bytes(path, (json.dumps(document, sort_keys=True) + "\n").encode())


@pytest.fixture
def store(tmp_path):
    return RawStore(tmp_path.resolve())


@pytest.fixture
def fourth(monkeypatch):
    core = importlib.import_module("tools.personal_memory.mechanism_campaign_fourth_continuation")
    monkeypatch.setattr(core.first, "_native", forbidden_native)
    return core


@pytest.fixture
def reporting(fourth):
    return importlib.import_module("tools.personal_memory.mechanism_campaign_fourth_continuation_reporting")


@pytest.fixture
def metadata_io(fourth, store, monkeypatch):
    # Only synthetic, test-owned fixtures should use the relocated root.
    for module in (fourth, fourth.first, fourth.second, fourth.third):
        monkeypatch.setattr(module, "ROOT", store.root)
    return store


def cell(cell_id, first_thread, *, target=False, regression=True, hole=False):
    protocol, arm = cell_id.split("_", 1)
    return {
        "cell_id": cell_id, "protocol": protocol, "arm": arm,
        "case_id": "xarray/codex/rel-7220",
        "status": UNSCORED if hole else "scored",
        "target": None if hole else target,
        "regression": None if hole else regression,
        "credit_stop": False, "owned_absence_verified": not hole,
        "formal_attempts": 0 if hole else 1,
        "roles": {
            role: {"stdin_submitted": True, "thread_sha256s": [thread(first_thread + index)]}
            for index, role in enumerate(ROLES)
        },
    }


@pytest.fixture
def original_plan():
    return existing_json(ROUND_42 / "prepare-001/plan.json", PREPARE_SHA)


@pytest.fixture
def protected_rows():
    return [
        cell(ORDER[0], 417),
        cell(ORDER[1], 419),
        cell(HOLE, 421, hole=True),
    ]


@pytest.fixture
def actual_counts():
    return existing_json(CAMPAIGN / "continuation-004/engineering-decision-001.json",
                         DECISION_SHA)["current_actual_accounting"]


@pytest.fixture
def frozen_decide():
    path = PROJECT / "tools/personal_memory/mechanism_prompt_round.py"
    tree = ast.parse(path.read_bytes())
    definition = next(node for node in tree.body
                      if isinstance(node, ast.FunctionDef) and node.name == "decide")
    namespace = {"CELLS": [(name, *name.split("_")) for name in ORDER]}
    # Run only the frozen, pure decision function at actual pytest time.
    exec(compile(ast.Module(body=[definition], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["decide"]


def test_selects_exact_saved_last_input_row_without_retraversing_old_slots(
        fourth, original_plan, protected_rows):
    original_bytes = deepcopy(original_plan)
    chosen = fourth.validate_roster(original_plan["cells"], protected_rows[:2], protected_rows[2])
    assert chosen == fourth.suffix_cells(original_plan) == [original_bytes["cells"][3]]
    assert original_plan == original_bytes
    assert [row["cell_id"] for row in chosen] == [LAST]
    exposure = chosen[0]["case"]["exposure"]["memory"]
    hashes = {
        "implementation": "3d14459dc48fbc58207c44589b1f8b566fcd5546e21e89bcf420a6f2d6d39d29",
        "review": "0fd6ce8c8803989a090ac8af2d85e756f43a64c0ce5a86c23ea93b18a6b9dc2f",
    }
    for role, known in hashes.items():
        assert exposure[role]["bytes"] == 3603
        assert exposure[role]["stdin_sha256"] == known


@pytest.mark.parametrize("fault", [
    "four_to_three", "wrong_order", "duplicate", "wrong_arm", "wrong_protocol",
])
def test_wrong_original_plan_coordinate_cannot_turn_a_started_cell_into_a_suffix(
        fourth, original_plan, protected_rows, fault):
    cells = original_plan["cells"]
    if fault == "four_to_three":
        cells.pop(0)
    elif fault == "wrong_order":
        cells[2], cells[3] = cells[3], cells[2]
    elif fault == "duplicate":
        cells[3] = deepcopy(cells[2])
    elif fault == "wrong_arm":
        cells[3]["arm"] = "none"
    else:
        cells[3]["protocol"] = "candidate"
    with pytest.raises(ValueError):
        fourth.validate_roster(cells, protected_rows[:2], protected_rows[2])


@pytest.mark.parametrize("fault", [
    "swapped", "dropped", "spurious_prefix_slot", "T_flip", "R_removed", "unverified_cleanup",
])
def test_scored_prefix_outcomes_and_ownership_remain_exact(fourth, original_plan, protected_rows, fault):
    prefix = protected_rows[:2]
    if fault == "swapped":
        prefix.reverse()
    elif fault == "dropped":
        prefix.pop()
    elif fault == "spurious_prefix_slot":
        prefix.append(cell(HOLE, 423))
    elif fault == "T_flip":
        prefix[1]["target"] = True
    elif fault == "R_removed":
        prefix[0]["regression"] = None
    else:
        prefix[1]["owned_absence_verified"] = False
    with pytest.raises(ValueError):
        fourth.validate_roster(original_plan["cells"], prefix, protected_rows[2])


@pytest.mark.parametrize("fields", [
    {"status": "scored", "target": False, "regression": True, "formal_attempts": 1},
    {"status": "budget_unknown"},
    {"target": False},
    {"regression": True},
    {"formal_attempts": 1},
    {"formal_attempts": False},
    {"cell_id": LAST},
])
def test_permanent_hole_cannot_be_scored_relabelled_or_given_a_formal_attempt(
        fourth, original_plan, protected_rows, fields):
    protected_rows[2].update(fields)
    with pytest.raises(ValueError):
        fourth.validate_roster(original_plan["cells"], protected_rows[:2], protected_rows[2])


@pytest.mark.parametrize("suffix_ids", [
    (ORDER[0],), (ORDER[1],), (HOLE,), (LAST, HOLE), (LAST, LAST),
])
def test_suffix_roster_cannot_retry_started_or_add_any_slot(
        fourth, original_plan, protected_rows, suffix_ids):
    rows = [cell(name, 423 + 2 * index) for index, name in enumerate(suffix_ids)]
    with pytest.raises(ValueError):
        fourth.validate_roster(original_plan["cells"], protected_rows[:2], protected_rows[2], rows)


@pytest.mark.parametrize("suffix_T", [False, True])
@pytest.mark.parametrize("suffix_R", [False, True, None])
def test_T_only_adoption_preserves_missing_candidate_and_observational_regression(
        fourth, protected_rows, frozen_decide, suffix_T, suffix_R):
    suffix = cell(LAST, 423, target=suffix_T, regression=suffix_R)
    decision = fourth.protected_decision([*protected_rows, suffix], frozen_decide)
    assert decision["targets"] == {ORDER[0]: False, ORDER[1]: False, HOLE: None, LAST: suffix_T}
    assert decision["protocol_adoption"] == "inconclusive"
    assert decision["all_four_T_known"] is False
    assert decision["memory_benefit"] == "unknown"
    assert decision["regression_used_for_adoption"] is False
    assert decision["production_promoted"] is False


def test_stopped_three_rows_do_not_fill_the_unstarted_fourth(fourth, protected_rows, frozen_decide):
    d = fourth.protected_decision(protected_rows, frozen_decide)
    assert d["targets"][HOLE] is d["targets"][LAST] is None
    assert d["protocol_adoption"] == "inconclusive"


def test_unchanged_ordinary_decision_observes_R_without_using_it_for_adoption(frozen_decide):
    rows = [cell(name, 100 + 2 * index, target=name == "candidate_memory",
                 regression=False) for index, name in enumerate(ORDER)]
    first = frozen_decide(rows)
    assert first["protocol_adoption"] == "adopt_development_candidate"
    assert first["regression_used_for_adoption"] is False and first["production_promoted"] is False
    for row in rows:
        row["regression"] = True
    assert frozen_decide(rows) == first
    rows[0]["target"] = True
    assert frozen_decide(rows)["protocol_adoption"] == "retain_incumbent"


@pytest.mark.parametrize("field", [
    "prior_historical_threads", "physical_starts_in_campaign", "formal_scored_in_campaign",
    "actual_campaign_roles", "historical_scope_total_from_prior_and_six_roles",
    "remaining_original_cells",
])
def test_history_ledger_cannot_substitute_arithmetic_for_original_physical_accounting(
        fourth, protected_rows, actual_counts, field):
    actual_counts[field] += 1
    with pytest.raises(ValueError):
        fourth.bind_history_prefix({thread(i) for i in range(1, 417)}, protected_rows, actual_counts)


def test_charges_six_retained_roles_including_both_guard_hole_roles(
        fourth, protected_rows, actual_counts):
    history = {thread(i) for i in range(1, 417)}
    expected = {thread(i) for i in range(1, 423)}
    assert fourth.bind_history_prefix(history, protected_rows, actual_counts) == expected
    assert len(history) == 416


@pytest.mark.parametrize("fault", ["prior_reuse", "one_missing_role", "same_role_twice", "extra_thread"])
def test_history_rejects_reused_missing_or_extra_actual_thread(fourth, protected_rows, actual_counts, fault):
    role_rows = protected_rows[2]["roles"]
    if fault == "prior_reuse":
        role_rows["review"]["thread_sha256s"] = [thread(17)]
    elif fault == "one_missing_role":
        role_rows.pop("review")
    elif fault == "same_role_twice":
        role_rows["review"]["thread_sha256s"] = role_rows["implementation"]["thread_sha256s"][:]
    else:
        role_rows["review"]["thread_sha256s"].append(thread(423))
    with pytest.raises(ValueError):
        fourth.bind_history_prefix({thread(i) for i in range(1, 417)}, protected_rows, actual_counts)


@pytest.mark.parametrize("started,roles", [(167, 334), (399, 797), (399, 798)])
def test_smallest_remaining_capacity_preserves_physical_denominators(fourth, started, roles):
    assert fourth.check_capacity(started, roles, 1) is None


@pytest.mark.parametrize("started,roles,prospective", [
    (400, 800, 1), (399, 799, 1), (167, 335, 1), (167, 334, 0),
    (399, 798, 2), (False, 334, 1), (167, 334.0, 1), (-1, 0, 1),
])
def test_capacity_rejects_an_overcap_or_nonphysical_request(fourth, started, roles, prospective):
    with pytest.raises(ValueError):
        fourth.check_capacity(started, roles, prospective)


def suffix_terminal(fourth, rows, *, status="completed"):
    rows = deepcopy(rows)
    for row in rows:
        row["directory"] = (fourth.SUFFIX / "cells" / row["cell_id"] / "xarray" / row["arm"]).as_posix()
    plan = {"path": fourth.PLAN.as_posix(), "sha256": "4" * 64}
    return {
        "schema": fourth.SUFFIX_SCHEMA, "plan_sha256": plan["sha256"],
        "status": status, "active_or_partial_cell": None, "error_type": None,
        "new_cards_written": 0, "production_promoted": False, "cells": rows,
    }, {"plan": plan}


def test_clean_budget_suffix_keeps_null_and_only_the_observed_role(fourth, protected_rows, frozen_decide):
    row = cell(LAST, 423, target=None, regression=None)
    row["status"] = "budget_unknown"
    row["roles"].pop("review")
    terminal, admission = suffix_terminal(fourth, [row])
    actual = fourth.suffix_results(terminal, admission)
    assert set(actual[0]["roles"]) == {"implementation"}
    assert actual[0]["target"] is actual[0]["regression"] is None
    decision = fourth.protected_decision([*protected_rows, *actual], frozen_decide)
    assert decision["protocol_adoption"] == "inconclusive"
    assert decision["targets"][LAST] is None


@pytest.mark.parametrize("fault", [
    "old_schema", "wrong_plan", "started_cell", "extra", "promoted", "new_card",
    "foreign_directory", "wrong_case", "unowned", "credit", "numeric_T", "budget_with_score",
])
def test_complete_suffix_acceptance_rejects_unqualified_outcomes(fourth, fault):
    terminal, admission = suffix_terminal(fourth, [cell(LAST, 423)])
    row = terminal["cells"][0]
    if fault == "old_schema":
        terminal["schema"] = fourth.third.SUFFIX_SCHEMA
    elif fault == "wrong_plan":
        terminal["plan_sha256"] = "5" * 64
    elif fault == "started_cell":
        row["cell_id"] = HOLE
    elif fault == "extra":
        terminal["cells"].append(deepcopy(row))
    elif fault == "promoted":
        terminal["production_promoted"] = True
    elif fault == "new_card":
        terminal["new_cards_written"] = 1
    elif fault == "foreign_directory":
        row["directory"] = row["directory"].replace("continuation-004", "continuation-003")
    elif fault == "wrong_case":
        row["case_id"] = "other/public-case"
    elif fault == "unowned":
        row["owned_absence_verified"] = False
    elif fault == "credit":
        row["credit_stop"] = True
    elif fault == "numeric_T":
        row["target"] = 0
    else:
        row["status"] = "budget_unknown"
    with pytest.raises(ValueError):
        fourth.suffix_results(terminal, admission)


@pytest.mark.parametrize("status", ["stopped_execution_exception", "stopped_credit_exhausted"])
def test_a_new_stop_has_an_explicit_inspection_path_and_no_complete_path(fourth, status):
    terminal, admission = suffix_terminal(fourth, [], status=status)
    terminal["active_or_partial_cell"] = LAST
    terminal["error_type"] = "SyntheticFault"
    assert fourth.suffix_results(terminal, admission, allow_stopped=True) == []
    with pytest.raises(ValueError):
        fourth.suffix_results(terminal, admission)
    terminal["active_or_partial_cell"] = HOLE
    with pytest.raises(ValueError):
        fourth.suffix_results(terminal, admission, allow_stopped=True)


@pytest.fixture
def recorded_scope():
    owned = existing_json(CAMPAIGN / "engineering/r42-partial-exact-owned-absence-001.json", OWNED_SHA)
    diagnosis = existing_json(CAMPAIGN / "engineering/r42-stopped-typed-diagnosis-001.json", DIAGNOSIS_SHA)
    stop = existing_json(ORIGINAL / "stopped-round-audit.json", STOP_SHA)
    prefix = stop["registered_prefix_observations"]
    top = {row["role"]: row["pid"] for row in prefix["top_pid_queries"]}
    return owned, prefix, diagnosis, top, stop


def test_saved_scoped_absence_preserves_old_failed_wait_and_native_pid_gap(fourth, recorded_scope):
    owned, prefix, diagnosis, top, stop = recorded_scope
    assert fourth.validate_partial_owned(owned, prefix, diagnosis, top) is None
    assert stop["actual_waits"]["controller_os_exit"] == 1
    assert stop["actual_waits"]["awake_helper_os_exit"] == 0
    assert stop["active_or_partial_cleanup_unverified"] is True
    assert stop["verified_registered_absence"] is False
    for role in ROLES:
        recorded = diagnosis["active_candidate_none"]["role_receipts"][role]
        assert recorded["credit_observation"] == "not_observed"
    assert {item["id"] for item in owned["registered_partial_checker_queries"]} == {3384, 3417, 3706, 3786}
    assert owned["native_pid_independent_query"] == "UNKNOWN_NO_NUMERIC_NATIVE_PID_RETAINED"


@pytest.mark.parametrize("fault", [
    "missing_pgid", "duplicate_query", "wrong_role", "wrong_run", "checker_eperm", "top_eperm",
    "workspace_alias", "workspace_eacces", "numeric_native_pid", "global_query", "killed_processes",
    "forged_authority", "fabricated_partial_evaluator", "rewritten_outer_flag", "missing_prefix_evaluator",
])
def test_saved_scope_verifier_rejects_substitution_or_overclaim(fourth, recorded_scope, fault):
    owned, prefix, diagnosis, top, _ = recorded_scope
    rows = owned["registered_partial_checker_queries"]
    if fault == "missing_pgid":
        rows.remove(next(row for row in rows if row["kind"] == "pgid"))
    elif fault == "duplicate_query":
        rows[0] = deepcopy(rows[1])
    elif fault == "wrong_role":
        rows[0]["role"] = next(role for role in ROLES if role != rows[0]["role"])
    elif fault == "wrong_run":
        rows[0]["run"] += 100
    elif fault == "checker_eperm":
        rows[0].update(absent=True, result="EPERM")
    elif fault == "top_eperm":
        prefix["top_pid_queries"][0].update(absent=True, result="EPERM")
    elif fault == "workspace_alias":
        owned["exact_saved_workspace_queries"][0]["exact_recorded_owned_path"] += "-other"
    elif fault == "workspace_eacces":
        owned["exact_saved_workspace_queries"][0].update(absent=True, result="EACCES")
    elif fault == "numeric_native_pid":
        owned["native_pid_independent_query"] = 12345
    elif fault == "global_query":
        owned["global_resource_enumeration"] = True
    elif fault == "killed_processes":
        owned["live_processes_terminated"] = True
    elif fault == "forged_authority":
        owned["continuation_authorized_by_this_artifact"] = True
    elif fault == "fabricated_partial_evaluator":
        owned["no_evaluation_requested_for_partial"] = False
    elif fault == "rewritten_outer_flag":
        owned["original_flags_unchanged"]["verified_registered_absence"] = True
    else:
        prefix["evaluator_queries"].pop()
    with pytest.raises(ValueError):
        fourth.validate_partial_owned(owned, prefix, diagnosis, top)


@pytest.fixture
def retained_roles(fourth, original_plan, recorded_scope):
    diagnosis = recorded_scope[2]
    scope = fourth.load(fourth.ORIGINAL_INPUTS["scope"])
    return original_plan, diagnosis, scope


def test_actual_retained_native_roles_bind_two_empty_inputs_and_four_checker_receipts(fourth, retained_roles):
    plan, diagnosis, scope = retained_roles
    bindings = fourth._partial_roles(plan, diagnosis, scope)
    assert set(bindings) == set(ROLES)
    for role, result in bindings.items():
        terminal = diagnosis["active_candidate_none"]["role_receipts"][role]
        assert result["stdin_submitted"] is True
        assert result["receipt_sha256"] == terminal["terminal"]["sha256"]
        assert result["thread_sha256s"] == terminal["thread_sha256s"]
        assert result["packet"] == {"memory_ids": [], "content_sha256": sha256(b"").hexdigest()}
    assert bindings["implementation"]["thread_sha256s"] != bindings["review"]["thread_sha256s"]


@pytest.mark.parametrize("fault", [
    "changed_stdin", "different_thread", "credit_event", "invented_formal_call",
    "boolean_attempts", "retry", "extra_evaluator", "stale_manifest_pin", "wrong_checker_exit", "wrong_checker_receipt",
])
def test_actual_role_and_checker_tuple_binding_rejects_tampered_copy(fourth, retained_roles, fault):
    plan, diagnosis, scope = retained_roles
    active = diagnosis["active_candidate_none"]
    role = active["role_receipts"]["implementation"]
    checker = diagnosis["active_checker_roster_for_Root_exact_scope_only"][0]
    if fault == "changed_stdin":
        role["stdin_sha256"] = "0" * 64
    elif fault == "different_thread":
        role["thread_sha256s"] = [thread(1)]
    elif fault == "credit_event":
        role["credit_observation"] = "observed"
    elif fault == "invented_formal_call":
        active["formal_evaluation_attempts_registered"] = 1
    elif fault == "boolean_attempts":
        active["formal_evaluation_attempts_registered"] = False
    elif fault == "retry":
        active["started_cell_never_retry"] = False
    elif fault == "extra_evaluator":
        active["registered_evaluator_resources"] = 1
    elif fault == "stale_manifest_pin":
        role["registry"]["sha256"] = "0" * 64
    elif fault == "wrong_checker_exit":
        checker["actual_registered_exit"] += 1
    else:
        checker["receipt"]["sha256"] = "0" * 64
    with pytest.raises(ValueError):
        fourth._partial_roles(plan, diagnosis, scope)


def test_actual_preview_and_prepared_suffix_reuse_the_original_last_row(fourth, original_plan):
    checked = fourth.verify_original_previews(original_plan)
    plan = fourth.expected_suffix_plan(original_plan)
    assert plan["round"] == 42 and plan["global_round"] == 52
    assert plan["execute_cell_ids"] == [LAST]
    assert plan["scored_original_cell_ids"] == list(ORDER[:2])
    assert plan["unscored_original_cell"] == HOLE
    assert plan["original_cell_rows"] == [original_plan["cells"][3]]
    for field in ("original_card", "environment", "model"):
        assert plan[field] == original_plan[field]
    assert plan["budgets_seconds"] == {"solver": 900, "review_reserve": 240, "evaluation": 180}
    assert plan["regression"] == "observation_only"
    assert len(checked) == 2
    canonical = plan["original_cell_rows"][0]
    for row, role in zip(checked, ROLES, strict=True):
        assert row["cell_id"] == LAST and row["role"] == role
        assert row["preview"] == canonical["role_prompt_refs"][role]
        assert row["effective_stdin_sha256"] == canonical["case"]["exposure"]["memory"][role]["stdin_sha256"]
        assert row["packet_bytes"] == 3603


def test_source_freeze_adds_only_two_modules_and_preserves_auxiliary_inputs(fourth, original_plan):
    prior = fourth.load(fourth.ORIGINAL_INPUTS["old_freeze"])
    amended = fourth.expected_freeze(original_plan)
    sources = amended["paid_sources"]
    additions = set(sources) - set(prior["paid_sources"])
    assert set(prior["paid_sources"]) <= set(sources)
    assert len(sources) == 20 and additions == {
        "tools/personal_memory/mechanism_campaign_fourth_continuation.py",
        "tools/personal_memory/mechanism_campaign_fourth_continuation_reporting.py",
    }
    assert all(sources[path] == digest for path, digest in original_plan["source_pins"].items())
    assert len(amended["auxiliary_sources"]) == 13 and amended["auxiliary_sources"] == prior["auxiliary_sources"]
    assert len(amended["source_archive"]) == 20
    assert all(v["sha256"] == sources[k] for k, v in amended["source_archive"].items())


@pytest.mark.parametrize("fault", ["drop", "same_count_wrong_path", "same_count_wrong_digest", "old_freeze"])
def test_round42_still_requires_exact_existing_18_source_epoch(fourth, original_plan, fault):
    pins = original_plan["source_pins"]
    one = next(iter(pins))
    if fault == "drop":
        pins.pop(one)
    elif fault == "same_count_wrong_path":
        pins["tools/public-example/not-part-of-original.py"] = pins.pop(one)
    elif fault == "same_count_wrong_digest":
        pins[one] = "0" * 64
    else:
        original_plan["source_pins"] = fourth.third.load(fourth.third.ORIGINAL_INPUTS["old_freeze"])["paid_sources"]
    with pytest.raises(ValueError):
        fourth.expected_freeze(original_plan)


def temp_archive(store, count):
    folder = Path(f"archive-fixture-{count}")
    sources, rows = {}, []
    for i in range(count):
        name = f"public_module_{i:02d}.py"
        source = f"fixture/{name}"
        raw = f"# public test fixture {count}/{i}\n".encode()
        archived = store.put_bytes(folder / "source-archive" / name, raw)
        sources[source] = archived["sha256"]
        rows.append({"source": source, "archive": archived["path"], "sha256": archived["sha256"]})
    plan = {"source_pins": sources}
    path = store.put_json(folder / "plan.json", plan)
    index = store.put_json(folder / "source-archive.json", rows)
    return Path(path["path"]), plan, index, rows


@pytest.mark.parametrize("count", [11, 14, 16, 18, 20])
def test_each_archive_is_bound_to_its_own_plan_and_real_file_digests(fourth, metadata_io, count):
    path, plan, index, rows = temp_archive(metadata_io, count)
    observed = fourth.verify_round_archive(path, plan)
    assert observed == [
        index, *({"path": row["archive"], "sha256": row["sha256"]} for row in rows)
    ]


@pytest.mark.parametrize("fault", ["drop_source", "same_size_wrong_source", "bad_digest", "repoint_archive"])
def test_future_20_source_archive_is_not_accepted_by_count_alone(fourth, metadata_io, fault):
    path, plan, index, rows = temp_archive(metadata_io, 20)
    if fault == "drop_source":
        rows.pop()
    elif fault == "same_size_wrong_source":
        rows[0]["source"] += ".alias"
    elif fault == "bad_digest":
        rows[0]["sha256"] = "0" * 64
    else:
        rows[0]["archive"] = rows[1]["archive"]
    metadata_io.put_json(index["path"], rows)
    with pytest.raises(ValueError):
        fourth.verify_round_archive(path, plan)


def test_archive_warm_and_fresh_code_namespaces_both_rehash_local_fixture_bytes(fourth, metadata_io):
    path, plan, _, rows = temp_archive(metadata_io, 20)
    warm = fourth.verify_round_archive
    fresh = fourth.isolated(warm)
    assert warm(path, plan) == fresh(path, plan)
    metadata_io.put_bytes(rows[0]["archive"], b"# changed in test temporary directory\n")
    for verify in (warm, fresh):
        with pytest.raises(ValueError):
            verify(path, plan)


@pytest.mark.parametrize("number,source_count", [(18, 11), (22, 14), (25, 18), (41, 18)])
def test_actual_ordinary_history_keeps_archive_epoch_in_warm_and_fresh_namespace(fourth, number, source_count):
    directory = CAMPAIGN / "rounds" / f"round-{number:03d}"
    warm = fourth.verify_historical_ordinary(directory, number)
    fresh = fourth.isolated(fourth.verify_historical_ordinary)(directory, number)
    assert warm == fresh
    assert warm.closed["status"] == "completed"
    assert len(warm.plan["source_pins"]) == source_count
    assert warm.closed_ref["path"].endswith(f"round-{number:03d}/execution-001/closed.json")
    archive = fourth.verify_round_archive(directory / "prepare-001/plan.json", warm.plan)
    assert len(archive) == source_count + 1


@pytest.mark.parametrize("number", [19, 23, 24, 42])
def test_original_stopped_round_cannot_reenter_ordinary_history(fourth, number):
    directory = CAMPAIGN / "rounds" / f"round-{number:03d}"
    with pytest.raises(ValueError):
        fourth.verify_historical_ordinary(directory, number)


@pytest.mark.parametrize("coordinate", ["relative", "absolute"])
def test_suffix_binding_leaves_pair_canonical_raw_and_absolute_auditor_coordinates(
        fourth, metadata_io, coordinate):
    expected = fourth.SUFFIX
    full = metadata_io.root / expected
    full.mkdir(parents=True)
    actual = expected if coordinate == "relative" else full
    assert fourth.execution_coordinates(actual, expected) == (expected, full)


@pytest.mark.parametrize("fault", ["wrong_epoch", "traversal", "alias", "unexpected_expected"])
def test_suffix_coordinates_cannot_be_aliased_or_repointed(fourth, metadata_io, fault):
    expected = fourth.SUFFIX
    full = metadata_io.root / expected
    full.mkdir(parents=True)
    supplied = expected
    if fault == "wrong_epoch":
        supplied = fourth.ORIGINAL
    elif fault == "traversal":
        supplied = expected.parent / "elsewhere" / ".." / expected.name
    elif fault == "alias":
        alias = full.parent / "alias-001"
        alias.symlink_to(full, target_is_directory=True)
        supplied = alias
    else:
        expected = Path("../unowned")
    with pytest.raises(ValueError):
        fourth.execution_coordinates(supplied, expected)


@pytest.mark.parametrize("leaf", [
    "request.json", "result.json", "implementation.json", "review.json",
    "evaluation/request.json", "evaluation/result.json",
])
def test_ordinary_raw_reference_checks_remain_strict_for_suffix_artifact_leaves(fourth, metadata_io, leaf):
    path = fourth.SUFFIX / "cells" / LAST / "xarray/memory" / leaf
    ref = metadata_io.put_json(path, {"public_synthetic_leaf": leaf})
    expected = metadata_io.root / path
    assert fourth._verify(ref, expected) == expected
    with pytest.raises(ValueError):
        fourth._verify({**ref, "path": str(expected)}, expected)
    with pytest.raises(ValueError):
        fourth._verify({**ref, "sha256": "0" * 64}, expected)


@pytest.mark.parametrize("coordinate", ["absolute", "relative", "old_original"])
def test_reporting_routes_absolute_and_relative_to_their_distinct_frozen_audit_leaves(
        fourth, reporting, metadata_io, monkeypatch, original_plan, coordinate):
    full = metadata_io.root / fourth.SUFFIX
    full.mkdir(parents=True)
    supplied = {"absolute": full, "relative": fourth.SUFFIX, "old_original": fourth.ORIGINAL}[coordinate]
    rows = [cell(LAST, 423)]
    threads = set()
    observed = []

    def proposal(_round_dir, plan):
        assert plan is original_plan
        return {}, {"incumbent": ""}

    def raw_binding(directory, row):
        observed.append(("raw", directory, row["cell_id"]))

    def exact_audit(directory, source_cell, row, plan_path, plan, protocol, prior_threads):
        assert protocol == "" and plan is original_plan and prior_threads is threads
        assert plan_path == metadata_io.root / ROUND_42 / "prepare-001/plan.json"
        assert source_cell == original_plan["cells"][3]
        observed.append(("audit", directory, row["cell_id"]))
        return ["synthetic checker sentinel"], ["synthetic evaluator sentinel"]

    monkeypatch.setattr(reporting.third.prior, "inspect_proposal", proposal)
    monkeypatch.setattr(fourth.first, "_verify_scored_binding", raw_binding)
    monkeypatch.setattr(reporting.close.previous, "_audit_cell", exact_audit)
    if coordinate == "old_original":
        with pytest.raises(ValueError):
            reporting._accepted_suffix_rows(supplied, rows, original_plan, threads)
        assert observed == []
    else:
        checkers, evaluators, accepted = reporting._accepted_suffix_rows(supplied, rows, original_plan, threads)
        assert observed == [("raw", fourth.SUFFIX, LAST), ("audit", full, LAST)]
        assert (checkers, evaluators, accepted) == (
            ["synthetic checker sentinel"], ["synthetic evaluator sentinel"], rows,
        )


@pytest.mark.parametrize("old_slot", [ORDER[0], ORDER[1], HOLE, "unexpected_duplicate"])
def test_new_epoch_contains_no_previous_started_or_added_condition(fourth, metadata_io, old_slot):
    (metadata_io.root / fourth.SUFFIX / "cells" / old_slot).mkdir(parents=True)
    with pytest.raises(ValueError):
        fourth._require_no_forbidden_suffix_paths()


def test_existing_suffix_execution_cannot_be_retried_even_if_other_anchors_are_unavailable(fourth, metadata_io):
    (metadata_io.root / fourth.SUFFIX).mkdir(parents=True)
    with pytest.raises(ValueError, match="already|resume|registered"):
        fourth.run_suffix("a" * 64, "b" * 64)


@pytest.mark.parametrize("number", [0, 19, 23, 24, 41, 42, 101, 43.0, True, "43"])
def test_ordinary_epoch_does_not_reenter_old_rounds_or_add_round101(fourth, number):
    with pytest.raises(ValueError):
        fourth._next_number(number)


def test_ordinary_index_only_accepts_43_through_100(fourth):
    assert fourth._next_number(43) == 43
    assert fourth._next_number(100) == 100


def required_credit_paths(fourth):
    completed_prefix_and_current_original = [
        CAMPAIGN / "rounds" / f"round-{number:03d}/execution-001"
        for number in range(1, 43)
    ]
    return [fourth.absolute(path) for path in (
        fourth.first.ORIGINAL, fourth.first.SUFFIX,
        fourth.second.ORIGINAL, fourth.second.SUFFIX,
        fourth.third.ORIGINAL, fourth.third.SUFFIX,
        *completed_prefix_and_current_original, fourth.SUFFIX,
    )]


def test_credit_checks_cover_historical_ordinary_and_all_protected_segments(fourth):
    seen = []
    fourth._credit_open(SimpleNamespace(_credit_open=seen.append))
    assert seen == required_credit_paths(fourth)


@pytest.mark.parametrize("blocked_index", [0, 1, 2, 3, 4, 5, 6, 23, 24, 27, 30, 46, 47, 48])
def test_sticky_credit_from_old_protected_or_ordinary_or_current_segment_is_not_ignored(fourth, blocked_index):
    expected = required_credit_paths(fourth)
    blocked_path = expected[blocked_index]
    seen = []

    def credit(path):
        seen.append(path)
        if path == blocked_path:
            raise ValueError("synthetic sticky credit stop")

    with pytest.raises(ValueError, match="sticky credit"):
        fourth._credit_open(SimpleNamespace(_credit_open=credit))
    assert seen == expected[:expected.index(blocked_path) + 1]


def execute_scoped_role():
    return prior.ProtocolBindings().run_role(
        "unit-no-provider", None, "public dummy task", "review", "", 1)


# Replaced by the controller's isolated namespace in the dummy arm above.
prior = None


@pytest.mark.parametrize("fault", ["changed_lease", "credit_on_last_historical", "credit_on_current"])
def test_actual_role_hook_rechecks_lease_and_current_credit_before_every_dispatch(
        fourth, metadata_io, monkeypatch, fault):
    lease = metadata_io.put_json("role-lease.json", {"status": "registered synthetic lease"})
    current = metadata_io.root / "current-role-credit-root"
    scopes = required_credit_paths(fourth)
    observed = []
    blocked = set()

    class FakeBase:
        credit_root = current

        def run_role(self, *args):
            observed.append(("dispatch", args[3]))
            return "local dummy terminal sentinel"

    def credit(path):
        observed.append(("credit", path))
        if path in blocked:
            raise ValueError("synthetic confirmed credit stop")

    def lease_check():
        observed.append(("lease", None))
        fourth.second._verify_role_lease(lease)

    campaign = SimpleNamespace(prior=SimpleNamespace(ProtocolBindings=FakeBase),
                               _arm=execute_scoped_role, _credit_open=credit)
    monkeypatch.setattr(fourth.first, "_arm_wrapper", lambda runner, freeze: runner._arm)
    hook = fourth.isolated(fourth.second._scoped_arm, _credit_open=fourth._credit_open)
    run = hook(campaign, {}, lease_check)
    assert run() == "local dummy terminal sentinel"
    assert observed == [("lease", None), *(("credit", p) for p in scopes + [current]), ("dispatch", "review")]
    observed.clear()
    if fault == "changed_lease":
        metadata_io.put_json("role-lease.json", {"status": "revoked in fixture"})
        expected = [("lease", None)]
    elif fault == "credit_on_last_historical":
        blocked.add(scopes[-2])
        expected = [("lease", None), *(("credit", p) for p in scopes[:-1])]
    else:
        blocked.add(current)
        expected = [("lease", None), *(("credit", p) for p in scopes + [current])]
    with pytest.raises(ValueError):
        run()
    assert observed == expected


@pytest.fixture
def science_fixture(fourth, metadata_io):
    diagnosis = existing_json(CAMPAIGN / "engineering/r42-stopped-typed-diagnosis-001.json", DIAGNOSIS_SHA)
    assessment = existing_json(fourth.PARTIAL_SCIENCE, SCIENCE_SHA)
    root_readback = existing_json(fourth.PARTIAL_ROOT_READ, SCIENCE_READBACK_SHA)
    # Replace the working copy's auxiliary leaves with one test-owned leaf.
    # The separate actual-pin test checks the unchanged real science evidence.
    assessment["raw_refs"] = [metadata_io.put_json("synthetic-public-evidence.json", {"public": "fixture"})]
    return assessment, root_readback, diagnosis


def test_actual_partial_science_and_root_readback_are_raw_bound_with_T_and_R_unset(fourth):
    assessment_ref = {"path": str(fourth.PARTIAL_SCIENCE), "sha256": SCIENCE_SHA}
    readback_ref = {"path": str(fourth.PARTIAL_ROOT_READ), "sha256": SCIENCE_READBACK_SHA}
    sci = fourth.verify_partial_science(assessment_ref, readback_ref)
    assert sci["formal"]["T"] is sci["formal"]["R"] is None
    assert sci["formal"]["formal_attempts"] == 0 and sci["formal"]["retry_permitted"] is False
    assert sci["publication_registered_validation"] == {
        "registered_checks": 2, "runs": 4, "proven_pairs": 2, "unknown_pairs": 0,
    }
    with pytest.raises(ValueError):
        fourth.verify_partial_science(assessment_ref, {**readback_ref, "sha256": "0" * 64})


@pytest.mark.parametrize("fault", [
    "missing_readback", "stale_assessment_ref", "wrong_cell", "false_target", "false_regression",
    "boolean_attempts", "graded_partial", "other_stop", "forged_issuer", "changed_registry_counts", "raw_leaf_tamper",
])
def test_partial_science_failure_blocks_admission_evidence(fourth, metadata_io, monkeypatch, science_fixture, fault):
    assessment, root_readback, diagnosis = science_fixture
    closed = fourth.ORIGINAL_INPUTS["diagnosis"]
    diagnostic_ref = metadata_io.put_json(closed["path"], diagnosis)
    monkeypatch.setattr(fourth, "ORIGINAL_INPUTS", {**fourth.ORIGINAL_INPUTS, "diagnosis": diagnostic_ref})
    if fault == "wrong_cell":
        assessment["cell_id"] = LAST
    elif fault == "false_target":
        assessment["formal"]["T"] = False
    elif fault == "false_regression":
        assessment["formal"]["R"] = False
    elif fault == "boolean_attempts":
        assessment["formal"]["formal_attempts"] = False
    elif fault == "graded_partial":
        assessment["formal"]["formal_attempts"] = 1
    elif fault == "changed_registry_counts":
        assessment["publication_registered_validation"]["runs"] += 1
    elif fault == "raw_leaf_tamper":
        metadata_io.put_json(assessment["raw_refs"][0]["path"], {"public": "changed"})
    assessment_ref = metadata_io.put_json(fourth.PARTIAL_SCIENCE, assessment)
    root_readback.update(assessment=assessment_ref, typed_diagnosis=diagnostic_ref)
    if fault == "stale_assessment_ref":
        root_readback["assessment"] = {**assessment_ref, "sha256": "0" * 64}
    elif fault == "other_stop":
        root_readback["original_stop"] = {**root_readback["original_stop"], "sha256": "0" * 64}
    elif fault == "forged_issuer":
        root_readback["issuer"] = "/unit-fixture"
    readback_ref = {"path": str(fourth.PARTIAL_ROOT_READ), "sha256": "0" * 64}
    if fault != "missing_readback":
        readback_ref = metadata_io.put_json(fourth.PARTIAL_ROOT_READ, root_readback)
    monkeypatch.setattr(fourth, "PARTIAL_SCIENCE_REF", assessment_ref)
    monkeypatch.setattr(fourth, "PARTIAL_ROOT_READ_REF", readback_ref)
    with pytest.raises(ValueError):
        fourth.verify_partial_science(assessment_ref, readback_ref)


def test_suffix_lease_checks_warm_raw_admission_and_science_before_native_role(
        fourth, metadata_io, monkeypatch):
    assessment = metadata_io.put_json("partial-assessment-fixture.json", {"status": "synthetic metadata"})
    readback = metadata_io.put_json("partial-readback-fixture.json", {"status": "synthetic metadata"})
    plan = metadata_io.put_json(fourth.PLAN, {"status": "synthetic metadata"})
    admission = metadata_io.put_json(fourth.ADMISSION, {
        "partial_science": assessment, "partial_science_root_readback": readback, "plan": plan,
    })
    go = metadata_io.put_json(fourth.GO, {"status": "synthetic metadata"})
    freeze = metadata_io.put_json(fourth.FREEZE, {"status": "synthetic metadata"})
    # Stop at the science seam. This does not manufacture successful admission
    # or verify the dummy science as a real production receipt.
    reached = []

    def stop_at_science(ref, root_ref):
        reached.append((ref, root_ref))
        return fourth._verify(ref)

    monkeypatch.setattr(fourth, "verify_partial_science", stop_at_science)
    lease = (admission, go, plan, freeze)
    fourth._verify_suffix_lease(*lease)
    assert reached == [(assessment, readback)]
    metadata_io.put_json(assessment["path"], {"status": "changed evidence"})
    with pytest.raises(ValueError):
        fourth._verify_suffix_lease(*lease)
    assert reached == [(assessment, readback), (assessment, readback)]
    metadata_io.put_json(go["path"], {"status": "revoked go"})
    with pytest.raises(ValueError):
        fourth._verify_suffix_lease(*lease)
    assert len(reached) == 2


def test_actual_original_pins_reject_bad_commitments_in_warm_and_isolated_namespaces(fourth, monkeypatch):
    real = fourth.protected_original
    current, rows = real()
    assert current["round_number"] == 42 and [row["cell_id"] for row in rows] == list(ORDER[:3])
    assert [(row["target"], row["regression"]) for row in rows] == [(False, True), (False, True), (None, None)]
    assert rows[2]["status"] == UNSCORED and rows[2]["owned_absence_verified"] is False
    assert rows[2]["cause"] == "unknown" and rows[2]["native_numeric_pid_independently_available"] is False
    assert {row["formal_attempts"] for row in rows[2:]} == {0}
    altered = deepcopy(fourth.ORIGINAL_INPUTS)
    altered["stop"]["sha256"] = "f" * 64
    monkeypatch.setattr(fourth, "ORIGINAL_INPUTS", altered)
    for read in (real, fourth.isolated(real)):
        with pytest.raises(ValueError):
            read()


def test_missing_new_exact_admission_refuses_at_the_admission_boundary(fourth, metadata_io, monkeypatch, original_plan):
    reached = []
    guarded = fourth.ADMISSION

    def original():
        reached.append("protected original")
        return original_plan, []

    monkeypatch.setattr(fourth, "protected_original", original)
    assert not (metadata_io.root / guarded).exists()
    with pytest.raises(ValueError):
        fourth.verify_admission()
    assert reached == ["protected original"]


class ProtectedRouteReached(Exception):
    """Routing sentinel. No stitch can be returned by this test."""


def test_history_for_R42_dispatches_only_through_single_verified_stitch(fourth, monkeypatch):
    def reached():
        raise ProtectedRouteReached

    monkeypatch.setattr(fourth, "verified_stitch", reached)
    with pytest.raises(ProtectedRouteReached):
        fourth.history_round(fourth.ROUND_DIR, 42, forbidden_native)


@pytest.mark.parametrize("round_number,epoch", [(19, "first"), (23, "second"), (24, "third")])
def test_earlier_protected_history_keeps_each_own_stitch_round_identity(fourth, monkeypatch, round_number, epoch):
    bridge = getattr(fourth, epoch)

    def reached():
        raise ProtectedRouteReached(epoch)

    monkeypatch.setattr(bridge, "verified_stitch", reached)
    directory = CAMPAIGN / "rounds" / f"round-{round_number:03d}"
    with pytest.raises(ProtectedRouteReached, match=epoch):
        fourth.history_round(directory, round_number, forbidden_native)


@pytest.fixture
def predecessor_fixture():
    closed = {"path": "synthetic/verified-two-segment-stitch.json", "sha256": "a" * 64}
    closure = {"path": "synthetic/new-suffix-closure.json", "sha256": "b" * 64}
    protocols = {"incumbent": {"sha256": sha256(b"").hexdigest()}}
    plan = {"round_number": 43, "previous_completed": closed, "previous_external_closure": closure,
            "protocols": deepcopy(protocols)}
    proposal = {"round": 43, "source_previous_closed": closed, "source_previous_external_closure": closure}
    proof = SimpleNamespace(closed_ref=closed, closure_ref=closure, plan={"protocols": protocols})
    return plan, proposal, proof


def test_ordinary_predecessor_guard_binds_both_stitch_coords_and_unchanged_incumbent(reporting, predecessor_fixture):
    assert reporting.validate_predecessor(*predecessor_fixture) is None


@pytest.mark.parametrize("fault", ["old_stop", "old_closure", "incumbent", "wrong_proposal", "wrong_round"])
def test_original_R42_stop_and_older_stitch_cannot_authorize_R43(reporting, predecessor_fixture, fault):
    plan, proposal, predecessor = predecessor_fixture
    if fault == "old_stop":
        plan["previous_completed"] = {"path": str(ORIGINAL / "closed.json"), "sha256": "a" * 64}
    elif fault == "old_closure":
        plan["previous_external_closure"] = {"path": str(ORIGINAL / "stopped-round-audit.json"), "sha256": STOP_SHA}
    elif fault == "incumbent":
        plan["protocols"]["incumbent"]["sha256"] = "d" * 64
    elif fault == "wrong_proposal":
        proposal["source_previous_closed"] = {**predecessor.closed_ref, "sha256": "0" * 64}
    else:
        proposal["round"] = plan["round_number"] = 42
    with pytest.raises(ValueError):
        reporting.validate_predecessor(plan, proposal, predecessor)


@pytest.mark.parametrize("fault", ["drop", "absent", "extra"])
def test_ordinary_release_cannot_replace_missing_four_sealed_science_evidence(
        fourth, metadata_io, monkeypatch, fault):
    release = {key: Path("local-science") / f"{key}.json"
               for key in ("full", "publication", "independent", "memory")}
    monkeypatch.setattr(fourth, "RELEASE_PATHS", release)
    refs = {tag: {"path": str(path), "sha256": "d" * 64} for tag, path in release.items()}
    if fault == "drop":
        refs.pop("memory")
    elif fault == "extra":
        refs["previous_epoch"] = refs["memory"]
    with pytest.raises(ValueError):
        fourth.verify_science_release(refs, None, None)


@pytest.fixture
def locally_registered_waits():
    wait_fields = {
        "controller_exec_session": 21, "awake_exec_session": 22,
        "controller_os_exit": 0, "awake_helper_os_exit": 0,
        "controller_os_wait_source": "synthetic unit witness",
    }
    suffix_closed = {"path": "test-only/closed.json", "sha256": "a" * 64}
    suffix_request = {"path": "test-only/request.json", "sha256": "b" * 64}
    plan = {"path": "test-only/plan.json", "sha256": "c" * 64}
    go = {"path": "test-only/go.json", "sha256": "d" * 64}
    proof = {
        "suffix_closed": suffix_closed, "suffix_request": suffix_request,
        "plan": plan, "launch_go": go, **wait_fields,
    }
    start = {"helper_pid": 202, "caffeinate_pid": 203}
    awake = {
        **start, "controller_pid": 201, "caffeinate_os_exit": 0,
        "argv": ["/usr/bin/caffeinate", "-i", "-w", "201"],
        "controller_request_sha256": suffix_request["sha256"], "controller_plan_sha256": plan["sha256"],
    }
    launch = {
        "schema": "prompt-rsi-native-launch/v1", "launch_owner": "/root", "round": 42, "global_round": 52,
        "request_sha256": suffix_request["sha256"], "launch_go_sha256": go["sha256"], "plan_sha256": plan["sha256"],
        "plan_path": plan["path"], "controller_pid": 201, "controller_exec_session": 21,
        "owned_awake_exec_session": 22, "owned_awake": start,
    }
    absent = {
        "verified": True, "closed_sha256": suffix_closed["sha256"], "request_sha256": suffix_request["sha256"],
        "permission_denied_counted_as_absent": False, "global_resource_enumeration": False,
        "live_processes_terminated": False, "actual_waits": wait_fields,
        "top_pid_queries": [{"role": role, "pid": pid, "absent": True, "result": "ESRCH"}
                            for role, pid in (("controller", 201), ("awake_helper", 202), ("caffeinate", 203))],
    }
    return absent, proof, {"os_pid": 201}, launch, start, awake


@pytest.mark.parametrize("fault", ["wait", "pid", "permission", "old_round", "wrong_go", "wrong_argv"])
def test_synthetic_wait_shape_rejects_reused_or_incomplete_suffix_evidence(reporting, locally_registered_waits, fault):
    absent, proof, request, launch, start, awake = locally_registered_waits
    assert reporting._owned_waits(*locally_registered_waits) is None
    if fault == "wait":
        absent["actual_waits"]["controller_os_exit"] = 1
    elif fault == "pid":
        absent["top_pid_queries"][0]["pid"] = 999
    elif fault == "permission":
        absent["top_pid_queries"][0]["result"] = "EPERM"
    elif fault == "old_round":
        launch["round"] = 24
    elif fault == "wrong_go":
        launch["launch_go_sha256"] = "f" * 64
    else:
        awake["argv"][-1] = "999"
    with pytest.raises(ValueError):
        reporting._owned_waits(absent, proof, request, launch, start, awake)


@pytest.mark.parametrize("fault", ["stale_go", "wrong_archive_commitment", "18_instead_of_20", "tampered_archive"])
def test_e4_ordinary_history_rechecks_new_epoch_raw_go_and_archive(
        fourth, metadata_io, monkeypatch, fault):
    # The preceding closure/stored role evidence is a controlling seam in this
    # test. The GO file, admission reference, archive index and archive leaves
    # below all go through the production raw reader and path checks.
    count = 18 if fault == "18_instead_of_20" else 20
    plan_path, plan, _, _ = temp_archive(metadata_io, count)
    directory = Path("synthetic-r43")
    admission_ref = metadata_io.put_json(fourth.ADMISSION, {"status": "synthetic pin only"})
    committed = fourth.verify_round_archive(plan_path, plan)
    if fault == "wrong_archive_commitment":
        committed[0]["sha256"] = "0" * 64
    plan_pin = fourth.file_ref(plan_path)["sha256"]
    go = {
        "schema": "prompt-rsi-extended-launch-go/v1", "round": 43, "plan_sha256": plan_pin,
        "source_pins": plan["source_pins"], "continuation_admission": admission_ref,
        "source_archive_pre_dispatch_commitments": committed,
    }
    go_ref = metadata_io.put_json(directory / "launch-go.json", go)
    closure_ref = metadata_io.put_json(directory / "controller-closure.json", {
        "launch_go_sha256": go_ref["sha256"], "plan_sha256": plan_pin, "plan_path": str(plan_path),
    })
    proof = SimpleNamespace(plan=plan, closure_ref=closure_ref)
    seen = []

    def completed_metadata(path, number, *, anchor=None):
        seen.append((path, number, anchor))
        return proof

    monkeypatch.setattr(fourth.second, "_metadata_closed", completed_metadata)
    if fault == "stale_go":
        metadata_io.put_json(go_ref["path"], {**go, "round": 44})
    elif fault == "tampered_archive":
        metadata_io.put_bytes(committed[-1]["path"], b"# fixture changed after commitment\n")
    with pytest.raises(ValueError):
        fourth.verify_historical_ordinary(directory, 43)
    assert seen == [(directory, 43, None)]
