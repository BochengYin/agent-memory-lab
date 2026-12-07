"""Provider-free exact-R24 third-continuation guard draft.

Root owns every test execution. These tests may import metadata modules only;
no native/scorer/environment loader, actor, Docker, auth, or OS query is run.
Future admission/stitch has no mocked positive proof. Synthetic documents are
real byte-hashed local fixtures, never replacements for production fixed pins.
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
ORDER = ("incumbent_none", "candidate_memory", "candidate_none", "incumbent_memory")
PREFIX_ORDER = ORDER[:2]
HOLE = "candidate_none"
SUFFIX_ORDER = ORDER[3:]
ROLES = ("implementation", "review")
UNSCORED = "unscored_source_guard_unknown"

RAW_GUARD_SPEC = {
    "descriptor": (
        "exact R24 original prefix ORDER[:2], scored F/P, immutable candidate-N hole",
        "only original last incumbent-M slot; no reordering/filling/retry",
        "R19/R23 actual validated stitches retained, original stopped flags unchanged",
    ),
    "lineage": (
        "272 prior actual threads plus six retained R24 roles is 278, including hole roles",
        "95 cells started, 92 formal, 190 additional roles; only one new slot/two roles",
        "actual prefix archives are epoch-specific; exact source identities, not just counts",
        "warm/cold verify all raw commitments; missing or mutated bytes reject",
    ),
    "closure": (
        "old STOP wait1/awake0 is never a successful ordinary predecessor",
        "prefix top3/checker17/evaluator4 observations are separate from partial8/checker2paths",
        "partial native numeric PID unknown and original false cleanup flags remain",
        "new suffix needs actual waits and owned evidence; new infra/credit STOP refuses advance",
    ),
    "cap": (
        "physical cells/actual role charges cannot exceed400/800; no round101",
        "R25 binds actual validated R24 stitch and actual new suffix closure",
        "all credit scopes, role lease/admission and all started slots remain protected",
    ),
    "display": (
        "scored T Boolean permits observational R null; clean budget-U has null T/R",
        "permanent candidate-N hole makes protocol adoption inconclusive/card contrast missing",
        "scored/owned-roster leaves use canonical project-relative execution",
        "cell audit receives exact absolute execution; foreign/alias coordinates rejected",
    ),
}


def thread(number):
    return sha256(f"synthetic third-continuation thread {number}".encode()).hexdigest()


@dataclass
class RawStore:
    root: Path

    def put_bytes(self, relative, raw):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return {"path": path.relative_to(self.root).as_posix(), "sha256": sha256(raw).hexdigest()}

    def put_json(self, relative, document):
        return self.put_bytes(relative, (json.dumps(document, sort_keys=True) + "\n").encode())

    def tamper(self, reference, change):
        path = self.root / reference["path"]
        document = json.loads(path.read_bytes())
        change(document)
        path.write_text(json.dumps(document, sort_keys=True) + "\n")


@pytest.fixture
def raw_store(tmp_path):
    return RawStore(tmp_path.resolve())


def cell(cell_id, first_thread, *, target=False, regression=True, hole=False):
    protocol, arm = cell_id.split("_")
    return {
        "cell_id": cell_id, "protocol": protocol, "arm": arm,
        "case_id": "xarray/codex/rel-7220",
        "status": UNSCORED if hole else "scored",
        "target": None if hole else target,
        "regression": None if hole else regression,
        "credit_stop": False, "owned_absence_verified": not hole,
        "formal_attempts": 0 if hole else 1,
        "roles": {
            role: {"stdin_submitted": True,
                   "thread_sha256s": [thread(first_thread + index)]}
            for index, role in enumerate(ROLES)
        },
    }


@pytest.fixture
def third():
    # New metadata bridge import must not invoke a native/scorer runtime loader.
    return importlib.import_module("tools.personal_memory.mechanism_campaign_third_continuation")


@pytest.fixture
def third_reporting():
    return importlib.import_module("tools.personal_memory.mechanism_campaign_third_continuation_reporting")


@pytest.fixture
def original_plan():
    return {
        "round_number": 24,
        "cells": [
            {"cell_id": name, "protocol": name.split("_")[0], "arm": name.split("_")[1],
             "opaque_original_full_stdin": f"exact frozen input {index}"}
            for index, name in enumerate(ORDER)
        ],
        "original_card": {"sha256": "a" * 64},
        "environment": {"sha256": "b" * 64},
        "model": {"model": "synthetic-fixed-model", "effort": "medium"},
        "solver_seconds": 900, "review_reserve_seconds": 240, "evaluation_seconds": 180,
    }


@pytest.fixture
def protected_rows():
    # Actual predecessor thread count is272. Two scored cells and the permanent
    # hole each retain two real roles; these synthetic identities model that fact.
    return {
        "prefix": [cell("incumbent_none", 273), cell("candidate_memory", 275)],
        "partial": cell(HOLE, 277, hole=True),
        "suffix": [cell("incumbent_memory", 279)],
        "prior_threads": {thread(index) for index in range(1, 273)},
        "expected_before": {"started": 95, "formal": 92, "roles": 190, "threads": 278},
        "conditional_after_one_scored_suffix": {
            "started": 96, "formal": 93, "roles": 192, "threads": 280, "four_T_known": 21,
        },
    }


@pytest.fixture
def frozen_decide():
    path = PROJECT / "tools/personal_memory/mechanism_prompt_round.py"
    tree = ast.parse(path.read_bytes())
    function = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "decide")
    namespace = {"CELLS": [(name, *name.split("_")) for name in ORDER]}
    # Only this frozen pure function is loaded; never the native module loader.
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["decide"]


def test_exact_prefix_hole_and_only_original_last_slot(third, original_plan, protected_rows):
    before = deepcopy((original_plan, protected_rows))
    selected = third.validate_roster(original_plan["cells"], protected_rows["prefix"],
                                     protected_rows["partial"])
    assert selected == original_plan["cells"][3:]
    assert selected[0]["cell_id"] == "incumbent_memory"
    assert (original_plan, protected_rows) == before


@pytest.mark.parametrize("ids", [
    ORDER[1:], tuple(reversed(ORDER)), ORDER[:3],
    (ORDER[0], ORDER[1], ORDER[1], ORDER[3]),
])
def test_original_roster_cannot_change_or_omit_started_slots(third, original_plan, protected_rows, ids):
    original_plan["cells"] = [{"cell_id": name, "protocol": name.split("_")[0],
                               "arm": name.split("_")[1]} for name in ids]
    with pytest.raises(ValueError):
        third.validate_roster(original_plan["cells"], protected_rows["prefix"], protected_rows["partial"])


@pytest.mark.parametrize("change", [
    lambda rows: rows.reverse(),
    lambda rows: rows.pop(),
    lambda rows: rows.append(deepcopy(rows[-1])),
    lambda rows: rows[0].update(target=None),
    lambda rows: rows[1].update(target=True),
    lambda rows: rows[1].update(regression=None),
])
def test_original_scored_prefix_not_reordered_filled_or_rejudged(
        third, original_plan, protected_rows, change):
    change(protected_rows["prefix"])
    with pytest.raises(ValueError):
        third.validate_roster(original_plan["cells"], protected_rows["prefix"], protected_rows["partial"])


@pytest.mark.parametrize("change", [
    lambda row: row.update(cell_id="incumbent_none"),
    lambda row: row.update(status="scored", target=False, regression=True),
    lambda row: row.update(status="budget_unknown"),
    lambda row: row.update(target=False),
    lambda row: row.update(regression=False),
])
def test_guard_hole_never_becomes_score_or_budget_unknown(
        third, original_plan, protected_rows, change):
    change(protected_rows["partial"])
    with pytest.raises(ValueError):
        third.validate_roster(original_plan["cells"], protected_rows["prefix"], protected_rows["partial"])


@pytest.mark.parametrize("suffix_ids", [ORDER[:1], ORDER[1:2], ORDER[2:3], ORDER[2:], ORDER[3:] * 2])
def test_suffix_cannot_retry_a_started_cell_or_add_second_slot(
        third, original_plan, protected_rows, suffix_ids):
    rows = [cell(name, 279 + index * 2) for index, name in enumerate(suffix_ids)]
    with pytest.raises(ValueError):
        third.validate_roster(original_plan["cells"], protected_rows["prefix"], protected_rows["partial"], rows)


@pytest.mark.parametrize("target", [False, True])
@pytest.mark.parametrize("regression", [False, True, None])
def test_known_last_score_cannot_fill_candidate_hole_or_authorize_adoption(
        third, protected_rows, frozen_decide, target, regression):
    suffix = cell("incumbent_memory", 279, target=target, regression=regression)
    rows = [*protected_rows["prefix"], protected_rows["partial"], suffix]
    result = third.protected_decision(rows, frozen_decide)
    assert result["targets"] == {"incumbent_none": False, "candidate_memory": False,
                                 "candidate_none": None, "incumbent_memory": target}
    assert result["protocol_adoption"] == "inconclusive"
    assert result["all_four_T_known"] is False
    assert result["memory_benefit"] == "unknown"
    assert result["regression_used_for_adoption"] is False
    assert result["production_promoted"] is False


def test_three_retained_rows_do_not_invent_the_unstarted_last_score(third, protected_rows, frozen_decide):
    result = third.protected_decision([*protected_rows["prefix"], protected_rows["partial"]], frozen_decide)
    assert result["targets"]["candidate_none"] is None
    assert result["targets"]["incumbent_memory"] is None
    assert result["protocol_adoption"] == "inconclusive"


@pytest.mark.parametrize("started,roles,prospective", [(95, 190, 1), (399, 798, 1), (399, 797, 1)])
def test_physical_capacity_uses_actual_cells_and_roles(third, started, roles, prospective):
    assert third.check_capacity(started, roles, prospective) is None


@pytest.mark.parametrize("started,roles,prospective", [
    (400, 800, 1), (399, 799, 1), (95, 191, 1), (-1, 0, 1),
    (95, 190, 0), (95.0, 190, 1), (95, True, 1),
])
def test_physical_capacity_rejects_over_cap_or_fabricated_role_charges(third, started, roles, prospective):
    with pytest.raises(ValueError):
        third.check_capacity(started, roles, prospective)


@pytest.fixture
def metadata_io(third, raw_store, monkeypatch):
    # Only low-level synthetic paths/archives/leases use a temporary root.
    # Never use this to turn a fabricated protected_original/admission into PASS.
    for module in (third, third.first, third.second):
        monkeypatch.setattr(module, "ROOT", raw_store.root)
    return raw_store


@pytest.fixture
def prior_counts():
    return {"settled_prefix_rounds": 23, "current_round_started": 3,
            "current_round_scored": 2, "physical_started_total": 95,
            "formal_scored_total": 92, "new_native_role_receipts_total": 190,
            "historical_threads_total": 278, "prospective_cells": 1,
            "prospective_roles_upper_bound": 2, "formal_outcome_prefilled": False}


def test_actual_six_retained_roles_charge_hole_before_one_new_slot(third, protected_rows, prior_counts):
    rows = [*protected_rows["prefix"], protected_rows["partial"]]
    actual = third.bind_history_prefix(protected_rows["prior_threads"], rows, prior_counts)
    assert actual == {thread(index) for index in range(1, 279)}
    assert len(actual) - 88 == 190


@pytest.mark.parametrize("fault", ["one_role_missing", "duplicate_thread", "prior_reuse", "extra_thread"])
def test_retained_partial_threads_cannot_be_dropped_reused_or_filled(
        third, protected_rows, prior_counts, fault):
    row = protected_rows["partial"]
    if fault == "one_role_missing":
        row["roles"].pop("review")
    elif fault == "duplicate_thread":
        row["roles"]["review"]["thread_sha256s"] = row["roles"]["implementation"]["thread_sha256s"]
    elif fault == "prior_reuse":
        row["roles"]["implementation"]["thread_sha256s"] = [thread(1)]
    else:
        row["roles"]["review"]["thread_sha256s"].append(thread(279))
    with pytest.raises(ValueError):
        third.bind_history_prefix(protected_rows["prior_threads"],
                                  [*protected_rows["prefix"], row], prior_counts)


@pytest.mark.parametrize("field", ["physical_started_total", "formal_scored_total",
    "new_native_role_receipts_total", "historical_threads_total", "prospective_cells"])
def test_exact_physical_counts_cannot_be_filled_from_round_number(
        third, protected_rows, prior_counts, field):
    prior_counts[field] += 1
    with pytest.raises(ValueError):
        third.bind_history_prefix(protected_rows["prior_threads"],
                                  [*protected_rows["prefix"], protected_rows["partial"]], prior_counts)


def suffix_terminal(third, store, original_plan, rows):
    for row in rows:
        row["directory"] = str(third.SUFFIX / "cells" / row["cell_id"] / "xarray" / row["arm"])
    admission = {"plan": store.put_json("suffix-plan.json", original_plan)}
    closed = {"schema": third.SUFFIX_SCHEMA, "plan_sha256": admission["plan"]["sha256"],
              "status": "completed", "cells": rows, "active_or_partial_cell": None,
              "error_type": None, "new_cards_written": 0, "production_promoted": False}
    return closed, admission


@pytest.mark.parametrize("regression", [False, True, None])
def test_only_incumbent_memory_scored_suffix_preserves_observational_R(
        third, raw_store, original_plan, protected_rows, regression):
    protected_rows["suffix"][0]["regression"] = regression
    terminal, admission = suffix_terminal(third, raw_store, original_plan, protected_rows["suffix"])
    rows = third.suffix_results(terminal, admission)
    assert rows[0]["cell_id"] == "incumbent_memory"
    assert rows[0]["regression"] is regression


def test_clean_budget_suffix_keeps_null_and_one_actual_role_without_filling_review(
        third, raw_store, original_plan, protected_rows, frozen_decide):
    row = protected_rows["suffix"][0]
    row.update(status="budget_unknown", target=None, regression=None)
    row["roles"].pop("review")
    terminal, admission = suffix_terminal(third, raw_store, original_plan, [row])
    accepted = third.suffix_results(terminal, admission)
    assert accepted[0]["target"] is accepted[0]["regression"] is None
    assert set(accepted[0]["roles"]) == {"implementation"}
    decision = third.protected_decision([*protected_rows["prefix"], protected_rows["partial"], *accepted], frozen_decide)
    assert decision["protocol_adoption"] == "inconclusive"
    assert decision["targets"]["incumbent_memory"] is None
    # This leaf does not certify a budget receipt; actual role/clean-deadline
    # proof remains mandatory in native_verify and the independent cell audit.


@pytest.mark.parametrize("fault", ["credit", "unowned", "numeric_T", "missing_T", "wrong_arm", "wrong_case", "two_slots"])
def test_completed_suffix_cannot_hide_wrong_conditions_or_unqualified_outcomes(
        third, raw_store, original_plan, protected_rows, fault):
    rows = protected_rows["suffix"]
    row = rows[0]
    if fault == "credit": row["credit_stop"] = True
    elif fault == "unowned": row["owned_absence_verified"] = False
    elif fault == "numeric_T": row["target"] = 0
    elif fault == "missing_T": row["target"] = None
    elif fault == "wrong_arm": row["arm"] = "none"
    elif fault == "wrong_case": row["case_id"] = "another/public-case"
    else: rows.append(deepcopy(row))
    terminal, admission = suffix_terminal(third, raw_store, original_plan, rows)
    with pytest.raises(ValueError):
        third.suffix_results(terminal, admission)


@pytest.mark.parametrize("status", ["stopped_execution_exception", "stopped_credit_exhausted", "revoked", "running"])
def test_new_suffix_STOP_never_becomes_a_completed_stitch(
        third, raw_store, original_plan, protected_rows, status):
    terminal, admission = suffix_terminal(third, raw_store, original_plan, protected_rows["suffix"])
    terminal.update(status=status, active_or_partial_cell="incumbent_memory", error_type="SyntheticFault")
    with pytest.raises(ValueError):
        third.suffix_results(terminal, admission)


@pytest.fixture
def owned_scope():
    paths = ["/synthetic/public/repository", "/synthetic/public"]
    top = {"controller": 101, "awake_helper": 102, "caffeinate": 103}
    prefix = {"verified": True,
              "top_pid_queries": [{"role": role, "pid": pid, "absent": True, "result": "ESRCH"}
                                  for role, pid in top.items()],
              "checker_queries": [{} for _ in range(17)],
              "evaluator_queries": [{} for _ in range(4)]}
    owned = {"schema": "personal-memory/stopped-partial-exact-owned-closure/v1",
             "status": "VERIFIED_REGISTERED_PARTIAL_SCOPE", "verified": True,
             "original_false_cleanup_flags_unchanged": True, "automatic_retry_or_admission": False,
             "cell_id": HOLE, "formal_attempts": 0, "formal_T": None, "formal_R": None,
             "native_numeric_pid": "UNKNOWN", "native_numeric_pid_independent_query_possible": False,
             "permission_denied_counted_as_absence": False, "global_host_or_resource_enumeration": False,
             "processes_terminated": False,
             "actual_controller_wait": {"session": 51147, "exit": 1, "chunk": "1733ee"},
             "actual_awake_wait": {"session": 34388, "exit": 0, "chunk": "d48975"},
             "known_exact_workspace_paths_absent": True,
             "exact_workspace_path_observations": [{"path": path, "absent": True, "result": "ENOENT"}
                                                   for path in paths]}
    return owned, prefix, {"exact_workspace_known_paths": paths}, top


def test_scope_validator_preserves_real_UNKNOWN_string_list_paths_and_failed_old_wait(third, owned_scope):
    assert third.validate_partial_owned(*owned_scope) is None


@pytest.mark.parametrize("fault", ["native_null", "native_pid", "native_verified", "old_wait_zero",
    "partial_scored", "retry", "permission_denied", "workspace_alias", "missing_checker", "missing_evaluator",
    "top_permission", "old_flags_rewritten"])
def test_partial_scope_cannot_upgrade_native_unknown_or_original_false_flags(third, owned_scope, fault):
    owned, prefix, registry, top = owned_scope
    if fault == "native_null": owned["native_numeric_pid"] = None
    elif fault == "native_pid": owned["native_numeric_pid"] = 12345
    elif fault == "native_verified": owned["native_numeric_pid_independent_query_possible"] = True
    elif fault == "old_wait_zero": owned["actual_controller_wait"]["exit"] = 0
    elif fault == "partial_scored": owned["formal_T"] = False
    elif fault == "retry": owned["automatic_retry_or_admission"] = True
    elif fault == "permission_denied": owned["permission_denied_counted_as_absence"] = True
    elif fault == "workspace_alias": registry["exact_workspace_known_paths"][0] += "-another"
    elif fault == "missing_checker": prefix["checker_queries"].pop()
    elif fault == "missing_evaluator": prefix["evaluator_queries"].pop()
    elif fault == "top_permission": prefix["top_pid_queries"][0].update(absent=False, result="EPERM")
    else: owned["original_false_cleanup_flags_unchanged"] = False
    with pytest.raises(ValueError):
        third.validate_partial_owned(owned, prefix, registry, top)


@pytest.fixture
def actual_partial_inputs(third):
    # Existing pinned public metadata only. This does not create/bless a future
    # admission, suffix closure, dispatch lease, or any native result.
    return {name: third.load(third.ORIGINAL_INPUTS[name])
            for name in ("plan", "partial", "registry", "owned")}


def test_actual_retained_role_stdin_threads_and_eight_checker_pins_are_verified(third, actual_partial_inputs):
    d = actual_partial_inputs
    bindings = third._partial_roles(d["plan"], d["partial"], d["registry"], d["owned"])
    assert set(bindings) == set(ROLES)
    assert all(row["stdin_submitted"] is True and row["packet"]["content_sha256"] == third.EMPTY
               for row in bindings.values())
    assert len(third.first._threads([{"roles": bindings}])) == 2


@pytest.mark.parametrize("fault", ["stdin", "packet", "thread", "receipt_hash", "manifest_hash",
    "projection_hash", "model", "checker_missing", "registry_identity", "checker_EPERM"])
def test_partial_role_or_raw_checker_tampering_rejects_without_reblessing_fixed_inputs(
        third, actual_partial_inputs, fault):
    d = deepcopy(actual_partial_inputs)
    info = d["partial"]["roles"]["implementation"]
    if fault == "stdin": info["actual_stdin_sha256"] = "a" * 64
    elif fault == "packet": info["memory_sha256"] = "a" * 64
    elif fault == "thread": info["thread_sha256s"] = ["a" * 64]
    elif fault == "receipt_hash": info["metadata_ref"]["sha256"] = "a" * 64
    elif fault == "manifest_hash": info["manifest_ref"]["sha256"] = "a" * 64
    elif fault == "projection_hash": info["projection_ref"]["sha256"] = "a" * 64
    elif fault == "model": d["plan"]["model"]["effort"] = "low"
    elif fault == "checker_missing": d["owned"]["checker_queries"].pop()
    elif fault == "registry_identity": d["registry"]["all_retained_registered_runs"][0]["pid"] += 1
    else: d["owned"]["checker_queries"][0]["pgid_query"].update(absent=False, result="EPERM")
    with pytest.raises(ValueError):
        third._partial_roles(d["plan"], d["partial"], d["registry"], d["owned"])


def make_archive(store, count):
    prefix = f"epoch-{count}"
    pins, rows = {}, []
    for index in range(count):
        name = f"module_{index:02d}.py"
        source = f"tools/public-fixture/{name}"
        raw = f"# epoch {count} public source {index}\n".encode()
        archive = store.put_bytes(f"{prefix}/source-archive/{name}", raw)
        pins[source] = archive["sha256"]
        rows.append({"source": source, "archive": archive["path"], "sha256": archive["sha256"]})
    plan = {"source_pins": pins}
    path = store.put_json(f"{prefix}/plan.json", plan)
    index = store.put_json(f"{prefix}/source-archive.json", rows)
    return Path(path["path"]), plan, index, rows


@pytest.mark.parametrize("count", [11, 14, 16, 18])
def test_epoch_specific_archive_contents_not_current_count_are_verified(third, metadata_io, count):
    path, plan, index, rows = make_archive(metadata_io, count)
    checked = third.verify_round_archive(path, plan)
    assert checked[0] == index
    assert len(checked) == count + 1
    assert {ref["sha256"] for ref in checked[1:]} == {row["sha256"] for row in rows}


@pytest.mark.parametrize("fault", ["missing", "equal_count_wrong_source", "bad_digest", "wrong_archive"])
def test_equal_source_count_cannot_hide_wrong_epoch_archive(third, metadata_io, fault):
    path, plan, index, rows = make_archive(metadata_io, 18)
    if fault == "missing": rows.pop()
    elif fault == "equal_count_wrong_source": rows[0]["source"] = "tools/public-fixture/alien.py"
    elif fault == "bad_digest": rows[0]["sha256"] = "a" * 64
    else: rows[0]["archive"] = rows[1]["archive"]
    metadata_io.put_json(index["path"], rows)
    with pytest.raises(ValueError):
        third.verify_round_archive(path, plan)


def test_warm_and_fresh_namespace_rehash_immutable_archive_bytes(third, metadata_io):
    path, plan, _, rows = make_archive(metadata_io, 18)
    warm = third.verify_round_archive
    cold = third.isolated(third.verify_round_archive)
    assert warm(path, plan) == cold(path, plan)
    (metadata_io.root / rows[0]["archive"]).write_bytes(b"changed after warm success\n")
    for verify in (warm, cold):
        with pytest.raises(ValueError): verify(path, plan)


@pytest.mark.parametrize("absolute_input", [False, True])
def test_execution_coordinate_explicit_relative_and_exact_absolute_roles(third, metadata_io, absolute_input):
    expected = third.SUFFIX
    exact = metadata_io.root / expected
    exact.mkdir(parents=True)
    actual = exact if absolute_input else expected
    relative, audit_absolute = third.execution_coordinates(actual, expected)
    assert relative == expected and not relative.is_absolute()
    assert audit_absolute == exact and audit_absolute.is_absolute()


@pytest.mark.parametrize("fault", ["foreign", "dotdot", "foreign_expected"])
def test_execution_coordinate_cannot_repoint_or_normalize_an_alias(third, metadata_io, fault):
    expected = third.SUFFIX
    (metadata_io.root / expected).mkdir(parents=True)
    supplied = expected
    if fault == "foreign": supplied = third.ORIGINAL
    elif fault == "dotdot": supplied = expected.parent / "other" / ".." / expected.name
    else: expected = Path("../foreign")
    with pytest.raises(ValueError):
        third.execution_coordinates(supplied, expected)


@pytest.mark.parametrize("leaf", ["request.json", "result.json", "implementation.json", "review.json",
                                   "evaluation/request.json", "evaluation/result.json"])
def test_real_reference_leaf_rejects_absolute_ref_and_bad_SHA_but_accepts_relative(
        third, metadata_io, leaf):
    relative = third.SUFFIX / "cells/incumbent_memory/xarray/memory" / leaf
    ref = metadata_io.put_json(relative, {"public": "synthetic metadata only"})
    expected = metadata_io.root / relative
    assert third._verify(ref, expected) == expected
    with pytest.raises(ValueError): third._verify({**ref, "path": str(expected)}, expected)
    with pytest.raises(ValueError): third._verify({**ref, "sha256": "0" * 64}, expected)


@pytest.mark.parametrize("number", [0, 19, 23, 24, 101, 25.0, True, "25"])
def test_ordinary_dispatch_cannot_reenter_protected_rounds_or_exceed100(third, number):
    with pytest.raises(ValueError): third._next_number(number)


def test_only25_through100_are_prospective_ordinary_round_numbers(third):
    assert third._next_number(25) == 25
    assert third._next_number(100) == 100


@pytest.mark.parametrize("old_slot", ORDER[:3])
def test_new_execution_forbids_any_already_started_original_slot(third, metadata_io, old_slot):
    (metadata_io.root / third.SUFFIX / "cells" / old_slot).mkdir(parents=True)
    with pytest.raises(ValueError): third._require_no_forbidden_suffix_paths()


def test_exclusive_existing_suffix_directory_refuses_retry_before_native_loader(third, metadata_io, monkeypatch):
    (metadata_io.root / third.SUFFIX).mkdir(parents=True)
    def forbidden(): raise AssertionError("native loader must not be reached")
    monkeypatch.setattr(third.first, "_native", forbidden)
    with pytest.raises(ValueError): third.run_suffix("a" * 64, "b" * 64)


def test_later_execution_blocks_advance_without_confusing_current_directory(third, metadata_io, monkeypatch):
    monkeypatch.setattr(third.second, "CAMPAIGN", Path("synthetic-future"))
    (metadata_io.root / "synthetic-future/rounds/round-026/execution-001").mkdir(parents=True)
    with pytest.raises(ValueError): third.second._verify_future_empty(25)


def credit_paths(third):
    return [third.absolute(path) for path in (
        third.first.ORIGINAL, third.first.SUFFIX, third.second.ORIGINAL,
        third.second.SUFFIX, third.ORIGINAL, third.SUFFIX)]


def test_credit_preserves_every_six_historical_or_current_physical_segment(third):
    seen = []
    third._credit_open(SimpleNamespace(_credit_open=seen.append))
    assert seen == credit_paths(third)


@pytest.mark.parametrize("index", range(6))
def test_credit_rejection_from_any_segment_is_not_swallowed(third, index):
    paths, seen = credit_paths(third), []
    def reject(path):
        seen.append(path)
        if path == paths[index]: raise ValueError("synthetic sticky credit stop")
    with pytest.raises(ValueError, match="sticky credit"):
        third._credit_open(SimpleNamespace(_credit_open=reject))
    assert seen == paths[:index + 1]


def test_revoked_role_lease_is_rehashed_after_a_previous_warm_read(third, metadata_io):
    ref = metadata_io.put_json("lease.json", {"status": "registered"})
    assert third.second._verify_role_lease(ref) is None
    metadata_io.tamper(ref, lambda value: value.update(status="revoked"))
    with pytest.raises(ValueError): third.second._verify_role_lease(ref)


@pytest.fixture
def predecessor_case():
    closed = {"path": "public/verified-r24-stitch.json", "sha256": "a" * 64}
    closure = {"path": "public/verified-new-one-slot-close.json", "sha256": "b" * 64}
    original = {"protocols": {"incumbent": {"sha256": "c" * 64}}}
    predecessor = SimpleNamespace(closed_ref=closed, closure_ref=closure, plan=original)
    plan = {"round_number": 25, "previous_completed": closed, "previous_external_closure": closure,
            "protocols": deepcopy(original["protocols"])}
    proposal = {"round": 25, "source_previous_closed": closed, "source_previous_external_closure": closure}
    return plan, proposal, predecessor


def test_R25_requires_actual_stitch_new_suffix_close_and_retained_incumbent(
        third_reporting, predecessor_case):
    assert third_reporting.validate_predecessor(*predecessor_case) is None


@pytest.mark.parametrize("fault", ["old_STOP", "old_external", "incumbent_swap", "proposal_detached", "wrong_round"])
def test_original_STOP_or_wrong_protocol_cannot_be_R25_predecessor(
        third_reporting, predecessor_case, fault):
    plan, proposal, predecessor = deepcopy(predecessor_case)
    if fault == "old_STOP": plan["previous_completed"] = {"path": "public/old-stopped-r24.json", "sha256": "a" * 64}
    elif fault == "old_external": plan["previous_external_closure"] = {"path": "public/old-incomplete-close.json", "sha256": "b" * 64}
    elif fault == "incumbent_swap": plan["protocols"]["incumbent"]["sha256"] = "d" * 64
    elif fault == "proposal_detached": proposal["source_previous_closed"] = {"path": "public/detached.json", "sha256": "a" * 64}
    else: plan["round_number"] = 26
    with pytest.raises(ValueError): third_reporting.validate_predecessor(plan, proposal, predecessor)


@pytest.mark.parametrize("counts", [
    {"tests_passed": 1, "tests_failed": 0, "tests_errors": 0, "tests_skipped": 0},
    {"tests_passed": 100, "tests_failed": 0, "tests_errors": 0, "tests_skipped": 0},
])
def test_entire_explicit_unit_counts_require_actual_no_error_no_skip(third, counts):
    assert third.validate_unit_green_counts(counts) is None


@pytest.mark.parametrize("field,value", [
    ("tests_passed", 0), ("tests_passed", True), ("tests_failed", 1),
    ("tests_errors", 1), ("tests_skipped", 1), ("tests_errors", False),
    ("tests_skipped", "0"), ("tests_failed", -1),
])
def test_unit_errors_skips_and_noninteger_green_counts_are_not_accepted(third, field, value):
    counts = {"tests_passed": 3, "tests_failed": 0, "tests_errors": 0, "tests_skipped": 0}
    counts[field] = value
    with pytest.raises(ValueError): third.validate_unit_green_counts(counts)


def test_missing_science_release_cannot_be_declared_reviewed(third):
    with pytest.raises(ValueError): third.verify_science_release({}, None, None)


def test_all_named_but_absent_science_refs_do_not_fake_a_future_positive(third, metadata_io, monkeypatch):
    paths = {key: Path("prospective-public") / f"{key}.json"
             for key in ("full", "publication", "independent", "memory")}
    monkeypatch.setattr(third, "RELEASE_PATHS", paths)
    refs = {key: {"path": str(path), "sha256": "a" * 64} for key, path in paths.items()}
    with pytest.raises(ValueError): third.verify_science_release(refs, None, None)
    # No positive future release/admission/stitch is fabricated by this test.


@pytest.mark.parametrize("fault", ["hash", "path"])
def test_actual_fixed_protected_reference_rejects_changed_commitment_in_warm_and_fresh_namespace(
        third, monkeypatch, fault):
    def forbidden(): raise AssertionError("native loader must not be reached")
    monkeypatch.setattr(third.first, "_native", forbidden)
    warm = third.protected_original
    cold = third.isolated(third.protected_original)
    # Positive read-only actual metadata, not a synthetic substitute for anchors.
    original, rows = warm()
    assert original["round_number"] == 24 and [row["cell_id"] for row in rows] == list(ORDER[:3])
    assert rows[2]["target"] is rows[2]["regression"] is None
    assert rows[2]["owned_absence_verified"] is False
    assert rows[2]["roles"].keys() == set(ROLES)
    assert cold() == (original, rows)
    changed = deepcopy(third.ORIGINAL_INPUTS)
    if fault == "hash": changed["closed"]["sha256"] = "0" * 64
    else: changed["closed"]["path"] = str(third.ROUND_DIR / "never-created-public-unit-closed.json")
    # Both readers receive the altered commitment, not altered actual bytes.
    monkeypatch.setattr(third, "ORIGINAL_INPUTS", changed)
    cold = third.isolated(third.protected_original)
    for reader in (warm, cold):
        with pytest.raises(ValueError): reader()


def test_missing_future_admission_refuses_after_real_protected_inputs(third, monkeypatch):
    def forbidden(): raise AssertionError("native loader must not be reached")
    monkeypatch.setattr(third.first, "_native", forbidden)
    missing = third.EPOCH / "unit-never-created-admission.json"
    assert not third.absolute(missing).exists()
    monkeypatch.setattr(third, "ADMISSION", missing)
    with pytest.raises(ValueError): third.verify_admission()


def test_three_holes_conditional_limit_never_prefills_actual_future_results(third, frozen_decide):
    rows, decisions = [], []
    for number in range(1, 101):
        batch = [cell(name, 1 + (number - 1) * 8 + index * 2,
                      hole=(number == 19 and name == "candidate_memory")
                           or (number == 23 and name == "incumbent_none")
                           or (number == 24 and name == "candidate_none"))
                 for index, name in enumerate(ORDER)]
        rows.extend(batch)
        decisions.append(third.protected_decision(batch, frozen_decide) if number == 24
                         else frozen_decide(batch))
    assert len(rows) == 400 and len(third.first._threads(rows)) == 800
    assert sum(row["status"] == "scored" for row in rows) == 397
    assert sum(result["all_four_T_known"] for result in decisions) == 97
    # Conditional maximum only: an additional real partial role/budget outcome
    # reduces scored/role counts; it is never filled by the round denominator.
    rows[24 * 4]["roles"].pop("review")
    rows[24 * 4].update(status="budget_unknown", target=None, regression=None)
    assert len(third.first._threads(rows)) == 799
    assert sum(row["status"] == "scored" for row in rows) == 396


def _bound_unit_role():
    return prior.ProtocolBindings().run_role("unit-no-provider", None, "public task", "review", "", 1)


def test_actual_role_hook_checks_lease_all_credit_scopes_and_current_before_dispatch(
        third, metadata_io, monkeypatch):
    events = []
    lease = metadata_io.put_json("role-lease.json", {"status": "registered"})
    current = metadata_io.root / "ordinary-current-output"
    class Binding:
        def __init__(self): self.credit_root = current
        def run_role(self, *args):
            events.append(("dispatch", args[3]))
            return "unit terminal sentinel, not a score"
    campaign = SimpleNamespace(prior=SimpleNamespace(ProtocolBindings=Binding),
                               _arm=_bound_unit_role,
                               _credit_open=lambda path: events.append(("credit", path)))
    # Only remove the unrelated frozen observer wrapper. The real scoped role
    # hook, raw lease verifier, and every credit call remain exercised.
    monkeypatch.setattr(third.first, "_arm_wrapper", lambda runner, freeze: runner._arm)
    def admission():
        events.append(("admission", None))
        third.second._verify_role_lease(lease)
    scoped = third.isolated(third.second._scoped_arm, _credit_open=third._credit_open)
    run = scoped(campaign, {}, admission)
    assert run() == "unit terminal sentinel, not a score"
    assert events[0] == ("admission", None) and events[-1] == ("dispatch", "review")
    assert [path for kind, path in events if kind == "credit"] == credit_paths(third) + [current]
    events.clear()
    metadata_io.tamper(lease, lambda value: value.update(status="revoked"))
    with pytest.raises(ValueError): run()
    assert events == [("admission", None)]


@pytest.fixture
def suffix_owned_documents():
    request_ref = {"path": "public/suffix/request.json", "sha256": "b" * 64}
    closed_ref = {"path": "public/suffix/closed.json", "sha256": "a" * 64}
    plan = {"path": "public/one-original-slot-plan.json", "sha256": "c" * 64}
    go = {"path": "public/new-go.json", "sha256": "d" * 64}
    waits = {"controller_exec_session": 21, "controller_os_exit": 0,
             "awake_exec_session": 22, "awake_helper_os_exit": 0,
             "controller_os_wait_source": "synthetic retained exact tool wait"}
    proof = {"suffix_closed": closed_ref, "suffix_request": request_ref,
             "launch_go": go, "plan": plan, **waits}
    request = {"os_pid": 201}
    awake_start = {"helper_pid": 202, "caffeinate_pid": 203}
    awake = {**awake_start, "controller_pid": 201, "caffeinate_os_exit": 0,
             "argv": ["/usr/bin/caffeinate", "-i", "-w", "201"],
             "controller_request_sha256": request_ref["sha256"],
             "controller_plan_sha256": plan["sha256"]}
    launch = {"schema": "prompt-rsi-native-launch/v1", "launch_owner": "/root",
              "round": 24, "global_round": 34, "request_sha256": request_ref["sha256"],
              "launch_go_sha256": go["sha256"], "plan_sha256": plan["sha256"],
              "plan_path": plan["path"], "controller_exec_session": 21,
              "owned_awake_exec_session": 22, "owned_awake": awake_start,
              "controller_pid": 201}
    absent = {"verified": True, "closed_sha256": closed_ref["sha256"],
              "request_sha256": request_ref["sha256"],
              "permission_denied_counted_as_absent": False,
              "global_resource_enumeration": False, "live_processes_terminated": False,
              "actual_waits": waits,
              "top_pid_queries": [{"role": role, "pid": pid, "absent": True, "result": "ESRCH"}
                                  for role, pid in (("controller", 201), ("awake_helper", 202), ("caffeinate", 203))]}
    return absent, proof, request, launch, awake_start, awake


def test_new_suffix_wait_leaf_binds_new_round24_launch_not_old_STOP(third_reporting, suffix_owned_documents):
    assert third_reporting._owned_waits(*suffix_owned_documents) is None


@pytest.mark.parametrize("fault", ["wait", "pid", "EPERM", "old_round", "wrong_GO", "wrong_argv"])
def test_new_suffix_waits_and_owned_roles_cannot_be_substituted(third_reporting, suffix_owned_documents, fault):
    absent, proof, request, launch, awake_start, awake = deepcopy(suffix_owned_documents)
    if fault == "wait": absent["actual_waits"] = {**absent["actual_waits"], "controller_os_exit": 1}
    elif fault == "pid": absent["top_pid_queries"][0]["pid"] = 999
    elif fault == "EPERM": absent["top_pid_queries"][0].update(absent=False, result="EPERM")
    elif fault == "old_round": launch["round"] = 23
    elif fault == "wrong_GO": launch["launch_go_sha256"] = "e" * 64
    else: awake["argv"][-1] = "999"
    with pytest.raises(ValueError):
        third_reporting._owned_waits(absent, proof, request, launch, awake_start, awake)


@pytest.mark.parametrize("number,epoch_sources", [(18, 11), (22, 14)])
def test_historical_ordinary_warm_and_fresh_readback_use_their_actual_epoch(
        third, monkeypatch, number, epoch_sources):
    def forbidden(): raise AssertionError("native loader must not be reached")
    monkeypatch.setattr(third.first, "_native", forbidden)
    directory = third.CAMPAIGN / "rounds" / f"round-{number:03d}"
    warm = third.verify_historical_ordinary
    cold = third.isolated(third.verify_historical_ordinary)
    actual = warm(directory, number)
    fresh = cold(directory, number)
    assert actual == fresh
    assert actual.closed["status"] == "completed"
    assert len(actual.plan["source_pins"]) == epoch_sources
    assert actual.closed_ref["path"].endswith(f"round-{number:03d}/execution-001/closed.json")


def test_original_R24_STOP_is_not_an_ordinary_completed_history_anchor(third, monkeypatch):
    def forbidden(): raise AssertionError("native loader must not be reached")
    monkeypatch.setattr(third.first, "_native", forbidden)
    with pytest.raises(ValueError): third.verify_historical_ordinary(third.ROUND_DIR, 24)
