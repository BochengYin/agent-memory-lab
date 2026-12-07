"""Exact-R23 second-continuation guards, using metadata only.

Root owns the first test execution. This file never launches a native actor,
scorer, environment qualifier, Docker, auth operation, or process query.
Positive proof claims are limited to real immutable protected metadata and
pure validators. Future suffix closure has no fabricated positive proof.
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
SUFFIX_ORDER = ORDER[1:]
ROLES = ("implementation", "review")
UNSCORED = "unscored_source_guard_unknown"

# These are acceptance requirements, not a substitute for executed assertions.
# Every subsequent test must call the real new validator, never a mock PASS.
RAW_GUARD_SPEC = {
    "admission": (
        "exact23 original zero formal prefix; first incN permanently unscored",
        "reject R19 admission, first-cell retry, reordered/duplicate suffix",
        "original false flags and missing controller closure stay unchanged",
    ),
    "closure": (
        "old controller wait 1 / awake wait 0; no fabricated old all-clean close",
        "old 3 top PIDs + 5 checker groups / 2 workspaces are scope-only",
        "unknown native PIDs do not become verified native absence",
        "fresh suffix has exactly three slots / six fresh roles",
        "any fresh infrastructure STOP, credit or revoked lease prevents advance",
    ),
    "lineage": (
        "266 historical threads include both permanent holes' partial roles",
        "R19 original, E1 suffix, R23 original, E2 suffix and current credit roots",
        "round24 predecessor is validated R23 stitch and actual new suffix close",
    ),
    "raw": (
        "warm and cold readbacks rehash every declared input",
        "tamper, missing pins, wrong epoch archives or arbitrary equal-count roster reject",
        "epoch-specific old 11 / E1 14 and current 16 source identities preserve bytes",
    ),
    "physical_budget": (
        "actual partial-role charges, not round*4; never exceed 400 cells / 800 roles",
        "398 scored / 98 four-known are conditional maxima with exactly two holes",
        "future UNKNOWN/partial faults never get filled as scores or completed roles",
    ),
}


def thread(number):
    return sha256(f"synthetic native thread {number}".encode()).hexdigest()


def cell(cell_id, first_thread, *, target=False, regression=True, stopped=False):
    protocol, arm = cell_id.split("_")
    return {
        "cell_id": cell_id,
        "protocol": protocol,
        "arm": arm,
        "status": UNSCORED if stopped else "scored",
        "target": None if stopped else target,
        "regression": None if stopped else regression,
        "credit_stop": False,
        "owned_absence_verified": not stopped,
        "roles": {
            role: {"thread_sha256s": [thread(first_thread + index)],
                   "stdin_submitted": True}
            for index, role in enumerate(ROLES)
        },
    }


@dataclass
class RawStore:
    root: Path

    def put_bytes(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
        return {"path": path.relative_to(self.root).as_posix(), "sha256": sha256(value).hexdigest()}

    def put_json(self, relative, value):
        return self.put_bytes(relative, (json.dumps(value, sort_keys=True) + "\n").encode())

    def tamper_json(self, reference, change):
        """Modify bytes without silently blessing the original commitment."""
        path = self.root / reference["path"]
        value = json.loads(path.read_bytes())
        change(value)
        path.write_text(json.dumps(value, sort_keys=True) + "\n")
        return value


@pytest.fixture
def raw_store(tmp_path):
    return RawStore(tmp_path.resolve())


@pytest.fixture
def ledger_facts():
    # 88 old-epoch roles, 22*8 additional roles, then the stopped R23's two.
    # Both unscored cells still own two genuine native-role identities.
    rows = []
    for number in range(1, 23):
        round_rows = [cell(name, 89 + (number - 1) * 8 + index * 2,
                           stopped=number == 19 and name == "candidate_memory")
                      for index, name in enumerate(ORDER)]
        rows.append({"round": number, "cells": round_rows})
    protected = cell("incumbent_none", 265, stopped=True)
    return {
        "historical_before_campaign": {thread(i) for i in range(1, 89)},
        "settled_prefix": rows,
        "protected23": protected,
        "all_consumed_threads": {thread(i) for i in range(1, 267)},
        "fresh_suffix": [cell(name, 267 + index * 2)
                         for index, name in enumerate(SUFFIX_ORDER)],
        "expected_complete23_scenario": {
            "started_cells": 92, "formal_scored": 90, "new_native_roles": 184,
            "historical_threads": 272, "four_T_known": 21, "permanent_holes": 2,
        },
    }


@pytest.fixture
def second():
    # Import only the new metadata module; it must not invoke _native at import.
    return importlib.import_module("tools.personal_memory.mechanism_campaign_second_continuation")


@pytest.fixture
def original_plan():
    return {
        "schema": "personal-memory/four-cell-environment/v1",
        "round_number": 23,
        "cells": [{"cell_id": name, "protocol": name.split("_")[0],
                   "arm": name.split("_")[1], "opaque_frozen_input": f"input-{index}"}
                  for index, name in enumerate(ORDER)],
        "original_card": {"sha256": "a" * 64},
        "environment": {"sha256": "b" * 64},
        "model": {"model": "synthetic-fixed-model", "effort": "medium"},
        "opaque_frozen_budget": {"solver_seconds": 900, "review_reserve_seconds": 240,
                                 "evaluation_seconds": 180},
    }


@pytest.fixture
def frozen_decide():
    # Execute only the frozen pure decision function, never its runtime module.
    path = PROJECT / "tools/personal_memory/mechanism_prompt_round.py"
    tree = ast.parse(path.read_bytes())
    function = next(node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name == "decide")
    namespace = {"CELLS": [(name, *name.split("_")) for name in ORDER]}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["decide"]


def suffix_terminal(second, raw_store, original_plan, rows):
    for row in rows:
        row.setdefault("case_id", "xarray/codex/rel-7220")
        row.setdefault("directory", str(second.SUFFIX / "cells" / row["cell_id"] / "xarray" / row["arm"]))
    admission = {"plan": raw_store.put_json("plan.json", original_plan)}
    closed = {
        "schema": second.SUFFIX_SCHEMA,
        "plan_sha256": admission["plan"]["sha256"],
        "status": "completed", "cells": rows, "active_or_partial_cell": None,
        "error_type": None, "new_cards_written": 0, "production_promoted": False,
    }
    return closed, admission


def test_exact23_suffix_preserves_original_inputs_and_omits_first_cell(second, original_plan):
    before = deepcopy(original_plan)
    expected = original_plan["cells"][1:]
    assert second.ROUND == 23
    assert tuple(second.ORDER) == ORDER
    assert tuple(second.SUFFIX_ORDER) == SUFFIX_ORDER
    assert second.suffix_cells(original_plan) == expected
    projected = second.expected_suffix_plan(original_plan)
    assert projected["original_cell_rows"] == expected
    assert projected["execute_cell_ids"] == list(SUFFIX_ORDER)
    assert projected["scored_original_cell_ids"] == []
    assert projected["unscored_original_cell"] == "incumbent_none"
    assert projected["original_card"] == original_plan["original_card"]
    assert projected["environment"] == original_plan["environment"]
    assert projected["model"] == original_plan["model"]
    assert original_plan == before


@pytest.mark.parametrize("ids", [
    ORDER[2:], ORDER[:3], tuple(reversed(ORDER)),
    (ORDER[0], ORDER[1], ORDER[1], ORDER[3]),
])
def test_original_roster_cannot_be_shortened_reordered_or_retried(second, original_plan, ids):
    original_plan["cells"] = [{"cell_id": name, "protocol": name.split("_")[0],
                               "arm": name.split("_")[1]} for name in ids]
    with pytest.raises(ValueError):
        second.suffix_cells(original_plan)


def test_exact_three_suffix_cells_are_real_validated_results(second, raw_store, original_plan, ledger_facts):
    rows = ledger_facts["fresh_suffix"]
    closed, admission = suffix_terminal(second, raw_store, original_plan, rows)
    assert second.suffix_results(closed, admission) == rows


@pytest.mark.parametrize("indices", [(0, 1), (1, 0, 2), (0, 1, 2, 2)])
def test_suffix_rejects_missing_reordered_or_duplicate_slots(second, raw_store, original_plan, ledger_facts, indices):
    rows = ledger_facts["fresh_suffix"]
    closed, admission = suffix_terminal(second, raw_store, original_plan, [rows[i] for i in indices])
    with pytest.raises(ValueError):
        second.suffix_results(closed, admission)


def test_suffix_cannot_retry_original_first_cell(second, raw_store, original_plan, ledger_facts):
    rows = [ledger_facts["protected23"], *ledger_facts["fresh_suffix"][:2]]
    closed, admission = suffix_terminal(second, raw_store, original_plan, rows)
    with pytest.raises(ValueError):
        second.suffix_results(closed, admission)


@pytest.mark.parametrize("status", ["stopped_execution_exception", "revoked", "running"])
def test_failed_or_incomplete_suffix_is_not_completed(second, raw_store, original_plan, ledger_facts, status):
    closed, admission = suffix_terminal(second, raw_store, original_plan, ledger_facts["fresh_suffix"])
    closed["status"] = status
    with pytest.raises(ValueError):
        second.suffix_results(closed, admission)


@pytest.mark.parametrize("m,n,contrast", [
    (True, False, "gain"), (False, True, "reverse"),
    (True, True, "tie"), (False, False, "tie"),
])
@pytest.mark.parametrize("incumbent_memory", [False, True])
def test_known_candidate_contrast_survives_permanent_control_unknown(
        second, ledger_facts, frozen_decide, m, n, contrast, incumbent_memory):
    rows = [ledger_facts["protected23"], cell("candidate_memory", 267, target=m),
            cell("candidate_none", 269, target=n),
            cell("incumbent_memory", 271, target=incumbent_memory)]
    decision = second.protected_decision(rows, frozen_decide)
    assert decision["protocol_adoption"] == "inconclusive"
    assert decision["all_four_T_known"] is False
    assert decision["memory_benefit"] == contrast
    assert decision["targets"] == {"incumbent_none": None, "candidate_memory": m,
                                    "candidate_none": n, "incumbent_memory": incumbent_memory}
    assert decision["regression_used_for_adoption"] is False
    assert decision["production_promoted"] is False


@pytest.mark.parametrize("unknown_cell", ["candidate_memory", "candidate_none"])
def test_only_unknown_candidate_endpoint_makes_card_contrast_missing(
        second, ledger_facts, frozen_decide, unknown_cell):
    rows = [ledger_facts["protected23"], *ledger_facts["fresh_suffix"]]
    row = next(item for item in rows if item["cell_id"] == unknown_cell)
    row.update(status="budget_unknown", target=None, regression=None)
    decision = second.protected_decision(rows, frozen_decide)
    assert decision["memory_benefit"] == "unknown"
    assert decision["targets"][unknown_cell] is None
    assert decision["protocol_adoption"] == "inconclusive"


@pytest.fixture
def metadata_io(second, raw_store, monkeypatch):
    # Only low-level public file validators use this synthetic root. Never use
    # it to bless protected_original(), verify_admission(), or verified_stitch().
    monkeypatch.setattr(second, "ROOT", raw_store.root)
    monkeypatch.setattr(second.first, "ROOT", raw_store.root)
    return raw_store


@pytest.fixture
def original_owned_documents():
    top = {"controller": 41734, "awake_helper": 41735, "caffeinate": 41736}
    observations = [{"role": role, "pid": pid, "result": "ESRCH", "absent": True}
                    for role, pid in top.items()]
    stop = {
        "actual_waits": {"controller_os_exit": 1, "awake_helper_os_exit": 0},
        "caffeinate_os_exit": 0,
        "registered_prefix_observations": {"top_pid_queries": observations},
    }
    partial = {"owned_workspace_exact_query_inputs_only": {
        "repository": "/synthetic/public/repository", "parent": "/synthetic/public"}}
    owned = {
        "schema": "personal-memory/r23-partial-independent-exact-owned-closure/v1",
        "status": "VERIFIED_REGISTERED_PARTIAL_SCOPE", "round": 23,
        "T": None, "R": None, "registered_partial_scope_verified": True,
        "formal_attempts": 0, "resume_or_new_admission_authorized_by_this_record": False,
        "native_numeric_pid_independent_query_possible": False,
        "registered_evaluator_resources": 0, "permission_denied_is_absence": False,
        "prior_top_three_queries_retained": observations,
        "actual_root_controller_wait": {"session": 47952, "exit": 1, "chunk": "2509ad"},
        "actual_root_awake_wait": {"session": 76993, "exit": 0, "chunk": "eac774"},
        "known_workspace_lstat_queries": [
            {"path": value, "result": "ENOENT", "absent": True}
            for value in partial["owned_workspace_exact_query_inputs_only"].values()
        ],
    }
    return owned, stop, partial, top


def test_original_scope_accepts_only_true_stopped_wait_and_native_pid_unknown(second, original_owned_documents):
    owned, stop, partial, top = original_owned_documents
    assert second.validate_original_owned(owned, stop, partial, top) is None
    assert owned["native_numeric_pid_independent_query_possible"] is False
    assert owned["T"] is owned["R"] is None


@pytest.mark.parametrize("fault", ["clean_exit_forgery", "native_absence_forgery", "formal_false",
                                    "authority_forgery", "eperm", "workspace_missing"])
def test_scoped_old_absence_cannot_upgrade_original_stop(second, original_owned_documents, fault):
    owned, stop, partial, top = original_owned_documents
    if fault == "clean_exit_forgery":
        owned["actual_root_controller_wait"]["exit"] = 0
        stop["actual_waits"]["controller_os_exit"] = 0
    elif fault == "native_absence_forgery":
        owned["native_numeric_pid_independent_query_possible"] = True
    elif fault == "formal_false":
        owned["T"] = False
    elif fault == "authority_forgery":
        owned["resume_or_new_admission_authorized_by_this_record"] = True
    elif fault == "eperm":
        owned["prior_top_three_queries_retained"][0]["result"] = "EPERM"
    else:
        owned["known_workspace_lstat_queries"].pop()
    with pytest.raises(ValueError):
        second.validate_original_owned(owned, stop, partial, top)


@pytest.fixture
def suffix_owned_documents(second, raw_store, original_plan, ledger_facts):
    plan_ref = raw_store.put_json("owned/plan.json", original_plan)
    closed_ref = raw_store.put_json("owned/closed.json", {"cells": ledger_facts["fresh_suffix"]})
    go_ref = raw_store.put_json("owned/go.json", {"synthetic": True})
    request = {"os_pid": 101}
    request_ref = raw_store.put_json("owned/request.json", request)
    start = {"controller_pid": 101, "helper_pid": 102, "caffeinate_pid": 103,
             "controller_request_sha256": request_ref["sha256"],
             "controller_plan_sha256": plan_ref["sha256"],
             "argv": ["/usr/bin/caffeinate", "-i", "-w", "101"]}
    awake = {**start, "caffeinate_os_exit": 0}
    waits = {"controller_exec_session": 11, "controller_os_exit": 0,
             "awake_exec_session": 12, "awake_helper_os_exit": 0,
             "controller_os_wait_source": "synthetic typed wait document"}
    proof = {"suffix_closed": closed_ref, "suffix_request": request_ref,
             "launch_go": go_ref, "plan": plan_ref, **waits}
    absence = {
        "verified": True, "closed_sha256": closed_ref["sha256"],
        "request_sha256": request_ref["sha256"],
        "permission_denied_counted_as_absent": False,
        "global_resource_enumeration": False, "live_processes_terminated": False,
        "top_pid_queries": [{"role": role, "pid": pid, "absent": True, "result": "ESRCH"}
                            for role, pid in (("controller", 101), ("awake_helper", 102), ("caffeinate", 103))],
        "actual_waits": dict(waits),
    }
    launch = {
        "schema": "prompt-rsi-native-launch/v1", "launch_owner": "/root",
        "round": 23, "global_round": 33, "request_sha256": request_ref["sha256"],
        "launch_go_sha256": go_ref["sha256"], "plan_sha256": plan_ref["sha256"],
        "plan_path": plan_ref["path"], "controller_exec_session": 11,
        "owned_awake_exec_session": 12, "owned_awake": start, "controller_pid": 101,
    }
    return absence, proof, request, launch, start, awake


def test_new_suffix_owned_waits_bind_actual_launch_documents(second, suffix_owned_documents):
    assert second.verify_owned_waits(*suffix_owned_documents) is None


@pytest.mark.parametrize("fault", ["wait", "eperm", "pid", "request", "round19", "argv", "go"])
def test_new_suffix_ownership_cannot_substitute_other_waits_or_resources(second, suffix_owned_documents, fault):
    absence, proof, request, launch, start, awake = suffix_owned_documents
    if fault == "wait":
        absence["actual_waits"]["controller_os_exit"] = 1
    elif fault == "eperm":
        absence["top_pid_queries"][0]["result"] = "EPERM"
    elif fault == "pid":
        absence["top_pid_queries"][1]["pid"] = 101
    elif fault == "request":
        absence["request_sha256"] = "f" * 64
    elif fault == "round19":
        launch["round"] = 19
    elif fault == "argv":
        awake["argv"] = ["/usr/bin/caffeinate", "-i", "-w", "999"]
    else:
        launch["launch_go_sha256"] = "e" * 64
    with pytest.raises(ValueError):
        second.verify_owned_waits(*suffix_owned_documents)


def make_archive(store, count):
    prefix = f"epoch-{count}"
    sources, rows = {}, []
    for number in range(count):
        name = f"module_{number:02d}.py"
        source = f"tools/synthetic/{name}"
        value = f"# immutable synthetic epoch {count} source {number}\n".encode()
        archived = store.put_bytes(f"{prefix}/source-archive/{name}", value)
        sources[source] = archived["sha256"]
        rows.append({"source": source, "archive": archived["path"], "sha256": archived["sha256"]})
    plan = {"source_pins": sources}
    plan_ref = store.put_json(f"{prefix}/plan.json", plan)
    index_ref = store.put_json(f"{prefix}/source-archive.json", rows)
    return Path(plan_ref["path"]), plan, index_ref, rows


@pytest.mark.parametrize("count", [11, 14, 16])
def test_archive_uses_its_own_exact_epoch_roster(second, metadata_io, count):
    path, plan, index_ref, rows = make_archive(metadata_io, count)
    checked = second.verify_round_archive(path, plan)
    assert checked[0] == index_ref
    assert len(checked) == count + 1
    assert {r["sha256"] for r in checked[1:]} == {r["sha256"] for r in rows}


def test_warm_and_fresh_namespace_archive_readback_both_reject_raw_tamper(second, metadata_io):
    path, plan, _, rows = make_archive(metadata_io, 16)
    warm = second.verify_round_archive
    cold = second.isolated(second.verify_round_archive)
    assert warm(path, plan) == cold(path, plan)
    (metadata_io.root / rows[0]["archive"]).write_bytes(b"changed after a successful warm verification\n")
    for verify in (warm, cold):
        with pytest.raises(ValueError):
            verify(path, plan)


@pytest.mark.parametrize("fault", ["missing", "wrong_digest", "equal_count_wrong_source", "wrong_archive_path"])
def test_archive_count_alone_is_insufficient(second, metadata_io, fault):
    path, plan, index_ref, rows = make_archive(metadata_io, 14)
    if fault == "missing":
        rows.pop()
    elif fault == "wrong_digest":
        rows[0]["sha256"] = "c" * 64
    elif fault == "equal_count_wrong_source":
        rows[0]["source"] = "tools/synthetic/unregistered.py"
    else:
        rows[0]["archive"] = rows[1]["archive"]
    (metadata_io.root / index_ref["path"]).write_text(json.dumps(rows) + "\n")
    with pytest.raises(ValueError):
        second.verify_round_archive(path, plan)


def test_two_holes_threads_and_one_role_partial_are_charged_from_actual_metadata(second, ledger_facts):
    prefix = ledger_facts["all_consumed_threads"]
    suffix = ledger_facts["fresh_suffix"]
    assert len(second.first._with_fresh(prefix, suffix)) == 272
    partial = deepcopy(suffix[:1])
    partial[0]["roles"].pop("review")
    partial[0].update(status="budget_unknown", target=None, regression=None)
    assert len(second.first._with_fresh(prefix, partial)) == 267
    assert len(second.first._threads([ledger_facts["protected23"]])) == 2
    r19 = ledger_facts["settled_prefix"][18]["cells"][1]
    assert r19["status"] == UNSCORED and len(second.first._threads([r19])) == 2
    for old in (r19, ledger_facts["protected23"]):
        stolen = deepcopy(suffix[:1])
        stolen[0]["roles"]["implementation"]["thread_sha256s"] = old["roles"]["review"]["thread_sha256s"]
        with pytest.raises(ValueError, match="reused"):
            second.first._with_fresh(prefix, stolen)


@pytest.mark.parametrize("number", [0, 19, 23, 101, 24.0, True, "24"])
def test_only_ordinary_rounds24_through100_can_be_new_rounds(second, number):
    with pytest.raises(ValueError):
        second._next_number(number)


def test_round100_is_last_original_slot_not_a_replacement101(second):
    assert second._next_number(24) == 24
    assert second._next_number(100) == 100


def test_credit_checks_all_four_protected_physical_segments(second):
    visited = []
    second._credit_open(SimpleNamespace(_credit_open=visited.append))
    assert visited == [second.absolute(p) for p in
                       (second.first.ORIGINAL, second.first.SUFFIX, second.ORIGINAL, second.SUFFIX)]


@pytest.mark.parametrize("position", range(4))
def test_credit_rejection_from_any_protected_segment_is_not_swallowed(second, position):
    paths = [second.absolute(p) for p in
             (second.first.ORIGINAL, second.first.SUFFIX, second.ORIGINAL, second.SUFFIX)]
    visited = []
    def reject(path):
        visited.append(path)
        if path == paths[position]:
            raise ValueError("synthetic confirmed-credit barrier")
    with pytest.raises(ValueError, match="confirmed-credit"):
        second._credit_open(SimpleNamespace(_credit_open=reject))
    assert visited == paths[:position + 1]


def test_protected_first_cell_cannot_be_rewritten_as_a_formal_failure(second, ledger_facts, frozen_decide):
    rows = [ledger_facts["protected23"], *ledger_facts["fresh_suffix"]]
    rows[0]["target"] = False
    with pytest.raises(ValueError):
        second.protected_decision(rows, frozen_decide)


def test_legal_budget_unknown_suffix_retains_null_instead_of_false(second, raw_store, original_plan, ledger_facts):
    rows = ledger_facts["fresh_suffix"]
    rows[0].update(status="budget_unknown", target=None, regression=None)
    closed, admission = suffix_terminal(second, raw_store, original_plan, rows)
    accepted = second.suffix_results(closed, admission)
    assert accepted[0]["target"] is accepted[0]["regression"] is None


@pytest.mark.parametrize("fault", ["credit", "unowned", "numeric_target", "score_missing"])
def test_completed_suffix_cannot_hide_infra_or_unscored_rows(second, raw_store, original_plan, ledger_facts, fault):
    rows = ledger_facts["fresh_suffix"]
    if fault == "credit": rows[0]["credit_stop"] = True
    elif fault == "unowned": rows[0]["owned_absence_verified"] = False
    elif fault == "numeric_target": rows[0]["target"] = 0
    else: rows[0]["target"] = None
    closed, admission = suffix_terminal(second, raw_store, original_plan, rows)
    with pytest.raises(ValueError):
        second.suffix_results(closed, admission)


@pytest.fixture
def reporting():
    return importlib.import_module("tools.personal_memory.mechanism_campaign_second_continuation_reporting")


def test_protected_actual_metadata_warm_and_fresh_namespace_never_cold_loads_runtime(second, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("native cold loader must not be called by metadata verification")
    monkeypatch.setattr(second.first, "_native", forbidden)
    warm = second.protected_original()
    cold = second.isolated(second.protected_original)()
    assert warm == cold
    plan, before = warm
    assert plan["round_number"] == 23 and len(plan["source_pins"]) == 14
    assert len(before) == 1 and before[0]["cell_id"] == "incumbent_none"
    assert before[0]["status"] == UNSCORED
    assert before[0]["target"] is before[0]["regression"] is None
    assert before[0]["owned_absence_verified"] is False
    assert before[0]["native_numeric_pid_independently_available"] is False
    assert before[0]["formal_attempts"] == 0
    threads = second.prefix_threads()
    assert len(threads) == 266
    assert second.first._threads(before) <= threads
    r19 = second.first.verified_stitch().closed["cells"][1]
    assert r19["status"] == UNSCORED and r19["target"] is r19["regression"] is None
    assert second.first._threads([r19]) <= threads
    stop = second.load(second.ORIGINAL_INPUTS["stop"])
    assert stop["active_or_partial_cleanup_unverified"] is True
    assert stop["verified_registered_absence"] is False
    assert second._directory_unstarted(second.ORIGINAL / "controller-closure.json")
    freeze = second.expected_freeze(plan)
    assert set(freeze["paid_sources"]) == set(plan["source_pins"]) | {str(p) for p in second.SOURCE_PATHS}
    assert len(freeze["paid_sources"]) == len(freeze["source_archive"]) == 16
    assert all(freeze["paid_sources"][name] == pin for name, pin in plan["source_pins"].items())


def test_arbitrary_equal_count_prior_sources_cannot_be_reblessed(second):
    old = second.load(second.ORIGINAL_INPUTS["old_freeze"])
    paid = dict(old["paid_sources"])
    original = next(iter(paid))
    paid["tools/synthetic/impostor.py"] = paid.pop(original)
    assert len(paid) == 14
    with pytest.raises(ValueError, match="prior epoch"):
        second.expected_freeze({"source_pins": paid})


@pytest.mark.parametrize("started,roles,prospective", [(89, 178, 3), (90, 179, 2), (399, 798, 1)])
def test_capacity_uses_actual_partial_charges_and_reserves_only_remaining_slots(second, started, roles, prospective):
    assert second.check_capacity(started, roles, prospective) is None


@pytest.mark.parametrize("started,roles,prospective", [
    (400, 800, 1), (399, 799, 1), (89, 178, 312),
    (89, 179, 3), (89, 178, 0), (89, 178, True),
])
def test_physical_capacity_rejects_overrun_or_invented_roles(second, started, roles, prospective):
    with pytest.raises(ValueError):
        second.check_capacity(started, roles, prospective)


def test_partial_count_charges_one_retained_role_without_inventing_the_other(second, reporting, ledger_facts):
    rows = deepcopy(ledger_facts["fresh_suffix"])
    assert reporting.partial_counts(rows) == (3, 6)
    rows[-1]["roles"].pop("review")
    rows[-1].update(status="budget_unknown", target=None, regression=None)
    assert reporting.partial_counts(rows) == (3, 5)
    rows[-1]["roles"]["invented_role"] = {"stdin_submitted": True}
    with pytest.raises(ValueError):
        reporting.partial_counts(rows)


def test_all_scored_remaining_slots_conditional_maxima_keep_both_holes(second, frozen_decide):
    rows, decisions = [], []
    for number in range(1, 101):
        cells = [cell(name, 89 + (number - 1) * 8 + index * 2,
                      stopped=(number == 19 and name == "candidate_memory")
                              or (number == 23 and name == "incumbent_none"))
                 for index, name in enumerate(ORDER)]
        rows.extend(cells)
        decisions.append(second.protected_decision(cells, frozen_decide) if number == 23 else frozen_decide(cells))
    assert len(rows) == 400
    assert len(second.first._threads(rows)) == 800
    assert sum(row["status"] == "scored" for row in rows) == 398
    assert sum(d["all_four_T_known"] for d in decisions) == 98
    # These are conditional maxima, not filled future campaign results.
    rows[23 * 4]["roles"].pop("review")
    rows[23 * 4].update(status="budget_unknown", target=None, regression=None)
    assert len(second.first._threads(rows)) == 799
    assert sum(row["status"] == "scored" for row in rows) == 397


def test_new_suffix_lease_is_rehashed_before_a_later_role(second, metadata_io):
    ref = metadata_io.put_json("lease.json", {"status": "registered"})
    assert second._verify_role_lease(ref) is None
    metadata_io.tamper_json(ref, lambda d: d.update(status="revoked"))
    with pytest.raises(ValueError):
        second._verify_role_lease(ref)


def _execute_bound_test_role():
    # The real _scoped_arm supplies this function's namespace-local prior.
    return prior.ProtocolBindings().run_role("synthetic-provider", None, "public task", "review", "", 1)


def test_actual_scoped_role_hook_checks_lease_all_old_credit_roots_and_current_before_dispatch(
        second, metadata_io, monkeypatch):
    events = []
    lease = metadata_io.put_json("role-lease.json", {"status": "registered"})
    current = metadata_io.root / "current-execution"
    class Binding:
        def __init__(self): self.credit_root = current
        def run_role(self, *args):
            events.append(("dispatch", args[3]))
            return "test terminal sentinel, not a score"
    campaign = SimpleNamespace(prior=SimpleNamespace(ProtocolBindings=Binding),
                               _arm=_execute_bound_test_role,
                               _credit_open=lambda path: events.append(("credit", path)))
    # Isolate only the already-frozen observer wrapper, not admission or score checks.
    monkeypatch.setattr(second.first, "_arm_wrapper", lambda runner, freeze: runner._arm)
    def admission():
        events.append(("admission", None))
        second._verify_role_lease(lease)
    run = second._scoped_arm(campaign, {}, admission)
    assert run() == "test terminal sentinel, not a score"
    credit_paths = [path for kind, path in events if kind == "credit"]
    assert credit_paths == [second.absolute(p) for p in
                            (second.first.ORIGINAL, second.first.SUFFIX, second.ORIGINAL, second.SUFFIX)] + [current]
    assert events[0][0] == "admission" and events[-1] == ("dispatch", "review")
    events.clear()
    metadata_io.tamper_json(lease, lambda d: d.update(status="revoked"))
    with pytest.raises(ValueError): run()
    assert events == [("admission", None)]


def test_original_first_slot_cannot_be_created_under_new_suffix(second, metadata_io):
    second._require_no_forbidden_suffix_paths()
    (metadata_io.root / second.SUFFIX / "cells" / "incumbent_none").mkdir(parents=True)
    with pytest.raises(ValueError):
        second._require_no_forbidden_suffix_paths()


def test_later_execution_prevents_advance(second, metadata_io):
    second._verify_future_empty(24)
    (metadata_io.root / second.CAMPAIGN / "rounds/round-025/execution-001").mkdir(parents=True)
    with pytest.raises(ValueError):
        second._verify_future_empty(24)


def test_history_selects_both_exact_stitches_without_substituting_old_stop(second, monkeypatch):
    class Selected(Exception): pass
    def first_stitch(): raise Selected("R19")
    def second_stitch(): raise Selected("R23")
    def ordinary(path, number, *, anchor=None): raise Selected(f"ordinary:{number}")
    monkeypatch.setattr(second.first, "verified_stitch", first_stitch)
    monkeypatch.setattr(second, "verified_stitch", second_stitch)
    for number, path, label in [(19, second.first.ROUND_DIR, "R19"), (23, second.ROUND_DIR, "R23")]:
        with pytest.raises(Selected, match=label): second.history_round(path, number, ordinary)
    with pytest.raises(Selected, match="ordinary:24"):
        second.history_round(second.CAMPAIGN / "rounds/round-024", 24, ordinary)


def test_missing_protected_anchors_cannot_validate_stitch(second, metadata_io, monkeypatch):
    # The synthetic root has no immutable protected anchors. Rejection occurs
    # before future admission/closure proofs; this does not test a later gate.
    def forbidden(*args, **kwargs): raise AssertionError("native cold loader forbidden")
    monkeypatch.setattr(second.first, "_native", forbidden)
    with pytest.raises(ValueError, match="expected a bounded ordinary file"):
        second.verified_stitch()


def test_r19_original_plan_cannot_be_the_r23_admission_template(second, original_plan):
    original_plan["round_number"] = 19
    with pytest.raises(ValueError):
        second.suffix_cells(original_plan)
