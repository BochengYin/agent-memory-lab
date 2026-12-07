"""Checks for the protected bookkeeping and closure. No runtime or provider import."""

import ast
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tools.personal_memory import mechanism_campaign_continuation as continuation


PROJECT = Path(__file__).resolve().parents[2]


def _cell(cell_id, thread, *, target=False):
    protocol, arm = cell_id.split("_")
    return {
        "cell_id": cell_id, "protocol": protocol, "arm": arm, "status": "scored",
        "target": target, "regression": True, "credit_stop": False, "owned_absence_verified": True,
        "roles": {"implementation": {"thread_sha256s": [f"{thread:064x}"]}},
    }


def _decide():
    filename = PROJECT / "tools/personal_memory/mechanism_prompt_round.py"
    parsed = ast.parse(filename.read_bytes())
    function = next(item for item in parsed.body if isinstance(item, ast.FunctionDef) and item.name == "decide")
    module = ast.Module(body=[function], type_ignores=[])
    symbols = {"CELLS": [(entry, *entry.split("_")) for entry in continuation.ORDER]}
    exec(compile(module, str(filename), "exec"), symbols)
    return symbols["decide"]


def test_existing_decision_does_not_adopt_from_two_segment_partial_target():
    decide = _decide()
    scores = [_cell(name, index, target=index == 1) for index, name in enumerate(continuation.ORDER)]
    assert decide(scores)["protocol_adoption"] == "adopt_development_candidate"
    scores[1].update(status=continuation.UNSCORED, target=None, regression=None, owned_absence_verified=False)
    decision = continuation._no_adoption(scores, decide)
    assert decision["targets"]["candidate_memory"] is None
    assert decision["protocol_adoption"] == "inconclusive"
    assert decision["memory_benefit"] == "unknown"
    assert not decision["regression_used_for_adoption"]


def test_suffix_slots_are_exact_and_never_restarted():
    admission = {"plan": {"sha256": "9" * 64}}
    candidate = _cell("candidate_none", 1)
    incumbent = _cell("incumbent_memory", 2)
    closed = {
        "schema": continuation.SUFFIX_SCHEMA, "plan_sha256": admission["plan"]["sha256"],
        "cells": [candidate, incumbent], "status": "completed", "error_type": None,
        "active_or_partial_cell": None, "production_promoted": False, "new_cards_written": 0,
    }
    assert continuation._suffix_results(closed, admission) == [candidate, incumbent]
    for cells in ([incumbent, candidate], [candidate], [candidate, incumbent, incumbent],
                  [_cell("incumbent_none", 3), incumbent], [_cell("candidate_memory", 3), incumbent]):
        with pytest.raises(ValueError):
            continuation._suffix_results({**closed, "cells": cells}, admission)
    with pytest.raises(ValueError):
        continuation._suffix_results({**closed, "status": "stopped_execution_exception"}, admission)


def test_threads_consumed_by_unscored_roles_cannot_be_reused():
    rows = [_cell("incumbent_none", 1), _cell("candidate_memory", 2)]
    rows[1].update(status=continuation.UNSCORED, target=None, regression=None)
    past = continuation._with_fresh({f"{100:064x}"}, rows)
    with pytest.raises(ValueError, match="reused"):
        continuation._with_fresh(past, [_cell("candidate_none", 2)])
    with pytest.raises(ValueError, match="reused"):
        continuation._threads([_cell("candidate_none", 3), _cell("incumbent_memory", 3)])


def test_future_round_bounds_preserve_original_physical_maximum():
    assert [continuation._next_number(num) for num in (20, 100)] == [20, 100]
    for invalid in (0, 19, 101, 20.0, True, "20"):
        with pytest.raises(ValueError):
            continuation._next_number(invalid)
    assert (18 * 4 + 2 + len(continuation.ORDER[2:]) + (continuation.LIMIT - continuation.ROUND) * 4) == 400
    assert 400 * len(continuation.ROLES) == 800


def test_current_credit_scope_includes_both_physical_segments():
    visited = []
    continuation._credit_open(SimpleNamespace(_credit_open=visited.append))
    assert visited == [continuation.ROOT / continuation.ORIGINAL, continuation.ROOT / continuation.SUFFIX]


@pytest.fixture
def stitched_evidence(monkeypatch):
    proof_ref = {"path": "suffix-protected-proof", "sha256": "4" * 64}
    request_ref = {"path": "registered-suffix", "sha256": "5" * 64}
    closed_ref = {"path": "closed-suffix", "sha256": "6" * 64}
    go_ref = {"path": "go", "sha256": "7" * 64}
    admission_ref = {"path": "admission", "sha256": "8" * 64}
    plan_ref = {"path": "plan", "sha256": "9" * 64}
    admission = {"plan": plan_ref}
    old = [_cell(name, index) for index, name in enumerate(continuation.ORDER[:2], 1)]
    old[1].update(status=continuation.UNSCORED, target=None, regression=None, owned_absence_verified=False)
    suffix = [_cell("candidate_none", 3), _cell("incumbent_memory", 4)]
    waits = {"controller_os_exit": 0, "awake_helper_os_exit": 0, "controller_exec_session": 19,
             "awake_exec_session": 20}
    roles = ("controller", "awake_helper", "caffeinate")
    top = [{"role": role, "pid": pid, "absent": True, "result": "ESRCH"}
           for pid, role in enumerate(roles, 9)]
    request = {"schema": continuation.SCHEMA, "os_pid": 9, "plan_sha256": plan_ref["sha256"],
               "plan_path": plan_ref["path"], "launch_go": go_ref}
    native_close = {"schema": continuation.SUFFIX_SCHEMA, "status": "completed", "cells": suffix,
                    "error_type": None, "active_or_partial_cell": None, "production_promoted": False,
                    "new_cards_written": 0, "plan_sha256": plan_ref["sha256"]}
    absence = {"verified": True, "closed_sha256": closed_ref["sha256"], "request_sha256": request_ref["sha256"],
               "permission_denied_counted_as_absent": False, "global_resource_enumeration": False,
               "checker_queries": [], "evaluator_queries": [], "top_pid_queries": top, "actual_waits": waits}
    start = {"controller_pid": 9, "helper_pid": 10, "caffeinate_pid": 11,
             "controller_plan_sha256": plan_ref["sha256"], "controller_request_sha256": request_ref["sha256"]}
    end = {**start, "caffeinate_os_exit": 0}
    launch = {"request_sha256": request_ref["sha256"], "launch_go_sha256": go_ref["sha256"],
              "plan_sha256": plan_ref["sha256"], "plan_path": plan_ref["path"], "launch_owner": "/root",
              "controller_exec_session": 19, "owned_awake_exec_session": 20, "owned_awake": start, "controller_pid": 9}
    proof = {"schema": continuation.SCHEMAS["suffix-closure"], "status": "verified_closed_suffix",
             "admission": admission_ref, "plan": plan_ref, "launch_go": go_ref,
             "suffix_request": request_ref, "suffix_closed": closed_ref, "controller_pid": 9,
             "caffeinate_os_exit": 0, "owned_absence_verified": True, "independent_owned_closure": "absence",
             "launch": "launch", "owned_awake_closed": "end", "owned_awake_request": "start",
             "previous_threads_checked": 236, "new_threads_checked": 2, "formal_scored_cells": 2, **waits}
    stitch = {"schema": continuation.SCHEMAS["stitch"], "status": "verified_two_segment_round",
              "round": 19, "admission": admission_ref, "original_closed": continuation.ORIGINAL_INPUTS["closed"],
              "original_stopped_audit": continuation.ORIGINAL_INPUTS["stop"], "unscored_original_cell": "candidate_memory",
              "suffix_closure": proof_ref, "decision": _decide()([*old, *suffix])}
    by_name = {"stitch-001.json": stitch, "controller-closure.json": proof, "request.json": request,
               "closed.json": native_close, "independent-owned-closure.json": absence,
               "launch.json": launch, "owned-awake-closed.json": end, "owned-awake-request.json": start}
    monkeypatch.setattr(continuation, "verify_admission", lambda: (admission_ref, admission, plan_ref, old))
    monkeypatch.setattr(continuation, "verify_go", lambda *args: go_ref)
    monkeypatch.setattr(continuation, "file_ref", lambda path: {"path": str(path), "sha256": "a" * 64})
    monkeypatch.setattr(continuation, "load", lambda ref, path: by_name[Path(path).name])
    monkeypatch.setattr(continuation, "_verify_owned_rosters", lambda *args: None)
    monkeypatch.setattr(continuation, "_directory_unstarted", lambda path: True)
    return stitch, proof, absence, native_close, old


def test_stitch_requires_two_physical_segments_and_actual_waits(stitched_evidence):
    stitch, proof, absence, native_close, old = stitched_evidence
    verified = continuation.verified_stitch()
    assert verified.closed["status"] == "verified_two_segment_round"
    assert tuple(row["cell_id"] for row in verified.closed["cells"]) == continuation.ORDER
    assert verified.closed["cells"][1]["status"] == continuation.UNSCORED
    proof["controller_os_exit"] = 1
    with pytest.raises(ValueError):
        continuation.verified_stitch()


def test_stitch_cannot_substitute_completed_old_or_treat_eperm_as_absence(stitched_evidence):
    stitch, proof, absence, native_close, old = stitched_evidence
    original = stitch["original_closed"]
    stitch["original_closed"] = proof["suffix_closed"]
    with pytest.raises(ValueError):
        continuation.verified_stitch()
    stitch["original_closed"] = original
    absence["top_pid_queries"][0]["result"] = "EPERM"
    with pytest.raises(ValueError):
        continuation.verified_stitch()


def _fixture_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, sort_keys=True) + "\n")
    return continuation.file_ref(path)


def _fixture_source(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# synthetic immutable bytes for a metadata-only check\n")
    return continuation.file_ref(path)


def _declared_suffix_cell(root, cell, first, service_pin):
    base = root / continuation.SUFFIX / "cells" / cell["cell_id"] / "xarray" / cell["arm"]
    score = {
        "target": cell["target"], "regression": cell["regression"], "status": "completed",
        "owned_evaluator_cleanup": [
            {"name": f"declared-container-{number}", "container_id": f"{number:064x}",
             "created": True, "removed": True, "network_none": True}
            for number in (first + 4, first + 5)
        ],
    }
    refs = {"request": _fixture_json(base / "request.json", {}),
            "result": _fixture_json(base / "result.json", {}),
            "evaluation_request": _fixture_json(base / "evaluation/request.json", {}),
            "evaluation_receipt": _fixture_json(base / "evaluation/result.json", score)}
    checks = []
    for index, role in enumerate(continuation.ROLES):
        number = first + index
        cell["roles"][role] = {"thread_sha256s": [f"{number:064x}"], "stdin_submitted": True,
                               "packet": {"memory_ids": ["synthetic-card"] if cell["arm"] == "memory" else []},
                               "receipt_sha256": _fixture_json(base / f"{role}.json", {})["sha256"]}
        manifest = _fixture_json(base / "verification" / role / "manifest.json", {
            "role": role, "service_source_sha256": service_pin,
            "runs": [{"run": 1, "process_pid": number, "process_group_id": number,
                      "exit_code": 0, "process_reaped": True, "process_group_absent": True}],
        })
        cell.setdefault("validation", {})[role] = {"trusted_verification": {
            "manifest_sha256": manifest["sha256"], "summary": {"registered_checks": 1, "runs": 1},
        }}
        checks.append({"cell_id": cell["cell_id"], "role": role, "run": 1, "journal_sha256": manifest["sha256"],
                       "pid": number, "pgid": number, "recorded_os_exit_code": 0,
                       "pid_query": {"absent": True, "result": "ESRCH"},
                       "pgid_query": {"absent": True, "result": "ESRCH"}})
    cell.update({f"{key}_sha256": ref["sha256"] for key, ref in refs.items()})
    cell.update(directory=str(base.relative_to(root)), evidence_pins={})
    _fixture_json(base / "independent-audit.json", cell)
    owned = [{**record, "cell_id": cell["cell_id"], "evaluation_receipt_sha256": refs["evaluation_receipt"]["sha256"],
              "absent": True} for record in score["owned_evaluator_cleanup"]]
    return checks, owned


@pytest.fixture
def raw_suffix(tmp_path, monkeypatch):
    """Use normal pinned-file functions on an exclusively owned metadata tree."""
    monkeypatch.setattr(continuation, "ROOT", tmp_path)
    auth = _fixture_json(tmp_path / continuation.CAMPAIGN / "authorization.json", {"synthetic_authorization": True})
    monkeypatch.setattr(continuation, "AUTHORIZATION", auth)
    service = _fixture_source(tmp_path / "tools/personal_memory/validation_evidence_v2.py")
    proposals = tmp_path / continuation.CAMPAIGN / "proposals"
    old_inc = _fixture_source(proposals / "round-019/incumbent.txt")
    old_proposal = _fixture_json(proposals / "round-019/proposal.json", {"rule_id": "old-rule", "dimension": "fixture"})
    original = {
        "source_pins": {service["path"]: service["sha256"]}, "original_card": {}, "environment": {},
        "model": {"model": "synthetic"}, "cells": [{"cell_id": name} for name in continuation.ORDER],
        "proposal": old_proposal, "protocols": {"incumbent": old_inc, "candidate": {"sha256": "b" * 64}},
        "previous_completed": {"sha256": "c" * 64}, "previous_external_closure": {"sha256": "d" * 64},
    }
    original_rows = [_cell("incumbent_none", 1), _cell("candidate_memory", 2)]
    original_rows[1].update(status=continuation.UNSCORED, target=None, regression=None, owned_absence_verified=False)
    for cell in original_rows:
        for role in cell["roles"].values():
            role.update(stdin_submitted=True, packet={"memory_ids": ["synthetic-card"] if cell["arm"] == "memory" else []})
        cell["validation"] = {}
    # Only the unchangeable historical branch is represented by synthetic
    # observations. Admissions, GO, source/owner declarations and pin readers
    # all check real files in the temporary root.
    monkeypatch.setattr(continuation, "protected_original", lambda: (original, original_rows))
    sources = {str(path): _fixture_source(tmp_path / path)["sha256"] for path in continuation.SOURCE_PATHS}
    aux = {str(path): _fixture_source(tmp_path / path)["sha256"] for path in continuation.DEPS}
    archives = {str(path): _fixture_source(tmp_path / continuation.EPOCH / "source-archive-002" / path.name)
                for path in continuation.SOURCE_PATHS}
    freeze = _fixture_json(tmp_path / continuation.EPOCH / "source-freeze-002.json", {
        "schema": continuation.SCHEMAS["source-freeze"], "original_plan": continuation.ORIGINAL_INPUTS["plan"],
        "paid_sources": {**original["source_pins"], **sources}, "auxiliary_sources": aux, "new_source_archive": archives,
    })
    expected = continuation.expected_suffix_plan(original)
    plan = _fixture_json(tmp_path / continuation.PLAN, expected)
    admission = {
        "schema": continuation.SCHEMAS["admission"], "issuer": "/root",
        "status": "ADMIT_ORIGINAL_UNSTARTED_SUFFIX_ONLY", "authority": auth,
        "old_inputs": continuation.ORIGINAL_INPUTS, "unscored_original_cell": "candidate_memory",
        "unscored_status": continuation.UNSCORED, "old_trigger": "unknown",
        "suffix_order": list(continuation.ORDER[2:]), "plan": plan, "source_freeze": freeze,
    }
    fixture_admission = _fixture_json(tmp_path / continuation.ADMISSION, admission)
    proofs = {key: _fixture_json(tmp_path / continuation.EPOCH / f"{key}-001.json", {"synthetic_outcome": True})
              for key in ("independent_review", "unit_green", "telemetry_fixture_green")}
    fixture = continuation.EPOCH / "engineering/public_guard_telemetry_fixture_002.py"
    green = _fixture_json(tmp_path / continuation.EPOCH / "prelaunch-green-001.json", {
        "schema": continuation.SCHEMAS["prelaunch-green"], "status": "verified_local_prelaunch_green",
        "issuer": "/root", "plan": plan, "source_freeze": freeze, **proofs,
        "unit_source": _fixture_source(tmp_path / continuation.UNIT_SOURCE),
        "telemetry_fixture_source": _fixture_source(tmp_path / fixture),
        "observer_source": continuation.file_ref(continuation.OBSERVER_SOURCE),
        "telemetry_guard_rejected_and_recorded": True, "independent_review_passed": True,
        "unit_os_exit": 0, "telemetry_os_exit": 0, "provider_or_docker_calls": 0,
    })
    go = _fixture_json(tmp_path / continuation.GO, {
        "schema": continuation.SCHEMAS["launch-go"], "status": "READY_FOR_SINGLE_RUN", "issuer": "/root",
        "admission": fixture_admission, "plan": plan, "source_freeze": freeze,
        **proofs, "green_evidence": green,
    })
    cells = [_cell("candidate_none", 31), _cell("incumbent_memory", 41)]
    first_checks, first_owned = _declared_suffix_cell(tmp_path, cells[0], 31, service["sha256"])
    last_checks, last_owned = _declared_suffix_cell(tmp_path, cells[1], 41, service["sha256"])
    base = tmp_path / continuation.SUFFIX
    request = _fixture_json(base / "request.json", {
        "schema": continuation.SCHEMA, "os_pid": 9, "plan_sha256": admission["plan"]["sha256"],
        "plan_path": admission["plan"]["path"], "launch_go": go,
    })
    closed = _fixture_json(base / "closed.json", {
        "schema": continuation.SUFFIX_SCHEMA, "status": "completed", "cells": cells,
        "error_type": None, "active_or_partial_cell": None, "production_promoted": False,
        "new_cards_written": 0, "plan_sha256": admission["plan"]["sha256"],
    })
    waits = {"controller_os_exit": 0, "awake_helper_os_exit": 0, "controller_exec_session": 19, "awake_exec_session": 20}
    top = [{"role": role, "pid": pid, "absent": True, "result": "ESRCH"}
           for pid, role in enumerate(("controller", "awake_helper", "caffeinate"), 9)]
    absent = {"verified": True, "closed_sha256": closed["sha256"], "request_sha256": request["sha256"],
              "permission_denied_counted_as_absent": False, "global_resource_enumeration": False,
              "checker_queries": first_checks + last_checks, "evaluator_queries": first_owned + last_owned,
              "top_pid_queries": top, "actual_waits": waits}
    awake = {"controller_pid": 9, "helper_pid": 10, "caffeinate_pid": 11,
             "controller_plan_sha256": admission["plan"]["sha256"], "controller_request_sha256": request["sha256"]}
    awake_start = _fixture_json(base / "owned-awake-request.json", awake)
    awake_end = _fixture_json(base / "owned-awake-closed.json", {**awake, "caffeinate_os_exit": 0})
    launch = _fixture_json(base / "launch.json", {"request_sha256": request["sha256"], "launch_go_sha256": go["sha256"],
                           "plan_sha256": admission["plan"]["sha256"], "plan_path": admission["plan"]["path"],
                           "launch_owner": "/root", "controller_exec_session": 19, "owned_awake_exec_session": 20,
                           "owned_awake": awake, "controller_pid": 9})

    def reseal():
        absence = _fixture_json(base / "independent-owned-closure.json", absent)
        proof = _fixture_json(base / "controller-closure.json", {
            "schema": continuation.SCHEMAS["suffix-closure"], "status": "verified_closed_suffix",
            "admission": fixture_admission, "plan": admission["plan"], "launch_go": go,
            "suffix_request": request, "suffix_closed": closed, "controller_pid": 9, "caffeinate_os_exit": 0,
            "owned_absence_verified": True, "independent_owned_closure": absence,
            "launch": launch, "owned_awake_closed": awake_end, "owned_awake_request": awake_start,
            "previous_threads_checked": 236, "new_threads_checked": 4, "formal_scored_cells": 2, **waits,
        })
        _fixture_json(tmp_path / continuation.STITCH, {
            "schema": continuation.SCHEMAS["stitch"], "status": "verified_two_segment_round", "round": 19,
            "admission": fixture_admission, "original_closed": continuation.ORIGINAL_INPUTS["closed"],
            "original_stopped_audit": continuation.ORIGINAL_INPUTS["stop"], "unscored_original_cell": "candidate_memory",
            "suffix_closure": proof, "decision": _decide()([*original_rows, *cells]),
        })

    # The controlled reader inputs are passed to a fresh interpreter without
    # importing or calling a provider, evaluator, Docker or an application loader.
    anchors = tmp_path / "fixture-controlled-reader-anchors.json"
    anchors.write_text(json.dumps([auth, original, original_rows]))
    reseal()
    return tmp_path, anchors, absent, reseal


def _cold_check(fixture_root, anchors):
    script = """
import json, sys
from pathlib import Path
from tools.personal_memory import mechanism_campaign_continuation as c
c.ROOT = Path(sys.argv[1])
auth, original, rows = json.loads(Path(sys.argv[2]).read_text())
c.AUTHORIZATION = auth
c.protected_original = lambda: (original, rows)
try:
    c.verified_stitch()
except ValueError:
    raise SystemExit(5)
"""
    return subprocess.run([sys.executable, "-B", "-c", script, str(fixture_root), str(anchors)],
                          cwd=PROJECT, capture_output=True, check=False, timeout=15)


def test_genuine_raw_stitch_warm_and_cold_reject_tampered_receipt(raw_suffix):
    root, anchors, absent, reseal = raw_suffix
    assert continuation.verified_stitch().closed["decision"]["protocol_adoption"] == "inconclusive"
    assert _cold_check(root, anchors).returncode == 0
    target = root / continuation.SUFFIX / "cells/candidate_none/xarray/none/review.json"
    target.write_text('{"tampered":true}')
    with pytest.raises(ValueError, match="immutable reference differs"):
        continuation.verified_stitch()
    assert _cold_check(root, anchors).returncode == 5


@pytest.mark.parametrize("roster", ["checker_queries", "evaluator_queries"])
def test_rehashed_owned_roster_cannot_omit_or_duplicate_actual_declaration(raw_suffix, roster):
    _, _, absence, reseal = raw_suffix
    original = list(absence[roster])
    for invalid in ([], original[:-1], [*original, original[-1]], [*original[:-1], original[0]]):
        absence[roster] = invalid
        reseal()
        with pytest.raises(ValueError, match="independent resource roster"):
            continuation.verified_stitch()


def test_round20_new_canonical_incumbent_ref_compares_raw_bytes(raw_suffix, monkeypatch):
    from tools.personal_memory import mechanism_campaign_continuation_reporting as reporting

    root, _, _, _ = raw_suffix
    campaign = root / continuation.CAMPAIGN
    monkeypatch.setattr(reporting.display, "ROOT", root)
    monkeypatch.setattr(reporting.display, "CAMPAIGN", campaign)
    monkeypatch.setattr(reporting.display, "authorization", lambda ref: continuation.load(ref))
    previous = continuation.verified_stitch()
    here = campaign / "proposals/round-020/revision-002"
    inc = _fixture_source(here / "incumbent.txt")
    (here / "candidate.txt").write_text("A different bounded experimental protocol.\n")
    candidate = continuation.file_ref(here / "candidate.txt")
    protocols = {"incumbent": inc, "candidate": candidate}
    proposal = _fixture_json(here / "proposal.json", {
        "round": 20, "revision": 2, "protocols": protocols, "rule_id": "round20", "dimension": "fixture",
        "rationale_zh": "测试", "falsifiable_prediction_zh": "前序证据可核对",
        "source_previous_closed": previous.closed_ref, "source_previous_external_closure": previous.closure_ref,
    })
    plan = {"round_number": 20, "authorization": continuation.AUTHORIZATION, "proposal": proposal,
            "protocols": protocols, "previous_completed": previous.closed_ref,
            "previous_external_closure": previous.closure_ref}
    assert inc["path"] != previous.plan["protocols"]["incumbent"]["path"]
    assert reporting.inspect_proposal(campaign / "rounds/round-020", plan)[0]["round"] == 20
    assert reporting._stitched_row()["T"]["candidate_memory"] is None
    (here / "incumbent.txt").write_text("Not the original incumbent.\n")
    with pytest.raises(ValueError, match="immutable reference differs"):
        reporting.inspect_proposal(campaign / "rounds/round-020", plan)


def test_guard_stop_capture_is_typed_and_never_required_for_original_stop(tmp_path, monkeypatch):
    from tools.personal_memory import source_guard_diagnostics as guard

    monkeypatch.setattr(continuation, "ROOT", tmp_path)
    path = tmp_path / "source-guard-stop.json"
    identity = "d" * 64
    pin = guard.FROZEN_GUARD_SOURCE_SHA256
    document = {
        "schema": guard.SCHEMA, "scope": "local_research_only_guard_metadata",
        "reason": "UNCLASSIFIED", "guard_substage": "unknown", "error_type": "UNCLASSIFIED",
        "phase": "unknown", "phase_evidence": "unknown", "guard_source_sha256": pin,
        "guard_code_and_source_pin_match": True, "case_identity_sha256": identity,
        "source_root_identity_sha256": None, "entry_identity": None, "target": None, "regression": None,
        "original_exception_rethrown": True, "observer_modified_candidate": False,
        "observer_retried_candidate_tree_hash": False, "observer_copied_candidate_tree": False,
        "observer_read_or_copied_symlink_target": False, "raw_exception_message_path_locals_or_content_recorded": False,
        "observed_monotonic_ns": 1,
    }
    ref = _fixture_json(path, document)
    stopped = {"controller_status": "stopped_execution_exception", "identity": identity, "guard_pin": pin}
    assert continuation.guard_diagnostic(path, error_type="RuntimeError", **stopped) == (ref, "unclassified_original_stop")
    known_type, _, reason, substage = next(entry for entry in guard._GUARD_SITES.values() if entry[0] == "ValueError")
    document.update(reason=reason, guard_substage=substage, error_type=known_type)
    ref = _fixture_json(path, document)
    assert continuation.guard_diagnostic(path, error_type="ValueError", **stopped) == (ref, "classified_original_guard_stop")
    assert continuation.guard_diagnostic(path, error_type="RuntimeError", **stopped) == (None, "capture_failed_or_mismatched")
    path.write_text('{"malformed')
    assert continuation.guard_diagnostic(path, error_type="ValueError", **stopped) == (None, "capture_failed_or_mismatched")


def _fixture_history(_):
    return _verified_round(continuation.ROUND_DIR, continuation.ROUND), set()


def _legacy_validate(plan):
    return _history(plan)


def _legacy_prepare(authority, proposal, output):
    return _history(proposal)


def _outer_validate(plan):
    return _legacy_metadata(_legacy_validate)(plan)


def _outer_prepare(authority, pin, proposal, output):
    return _legacy_metadata(_legacy_prepare)(authority, proposal, output)


def test_stitched_history_in_both_native_metadata_consumers(raw_suffix):
    campaign = SimpleNamespace(
        _history_state=_fixture_history, _verified_round=None,
        validate=_outer_validate, prepare=_outer_prepare,
        _authority=None, _round_path=None, _environment_path=None, _protocol=None, _ref=None, _pinned=None,
    )
    _, validate, prepare = continuation.native_epoch(campaign, {"paid_sources": {}})
    for result in (validate({"round": 20}), prepare(None, None, {"round": 20}, None)):
        assert result[0].closed["cells"][1]["status"] == continuation.UNSCORED
    path = continuation.absolute(continuation.SUFFIX / "closed.json")
    path.write_text('{"tampered":true}')
    with pytest.raises(ValueError, match="immutable reference differs"):
        validate({"round": 20})
    with pytest.raises(ValueError, match="immutable reference differs"):
        prepare(None, None, {"round": 20}, None)
