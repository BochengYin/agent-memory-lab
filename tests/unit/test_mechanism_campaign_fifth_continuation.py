"""Provider-free checks for the three-slot R50 continuation and its reporting."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.personal_memory import mechanism_campaign_fifth_continuation as core
from tools.personal_memory import mechanism_campaign_fifth_continuation_reporting as report
from tools.personal_memory import mechanism_fourcell_reporting as fourcell


def thread(number):
    return sha256(f"E5 synthetic thread {number}".encode()).hexdigest()


def ref(name):
    return {"path": name, "sha256": sha256(name.encode()).hexdigest()}


def cell(cell_id):
    protocol, arm = cell_id.split("_", 1)
    return {"cell_id": cell_id, "protocol": protocol, "arm": arm}


def score(cell_id, target=False, regression=True, *, state="scored"):
    row = cell(cell_id)
    return {**row, "status": state, "target": target, "regression": regression,
            "credit_stop": False, "owned_absence_verified": True,
            "case_id": "xarray/codex/rel-7220",
            "directory": str(core.SUFFIX / "cells" / cell_id / "xarray" / row["arm"])}


def terminal(rows, *, status="completed", active=None, error=None):
    return {"schema": core.SUFFIX_SCHEMA, "plan_sha256": "a" * 64, "status": status,
            "active_or_partial_cell": active, "error_type": error, "cells": rows,
            "new_cards_written": 0, "production_promoted": False}


@pytest.fixture
def suffix_admission():
    return {"plan": {"sha256": "a" * 64}}


@pytest.fixture
def original_plan():
    return {"round_number": 50, "cells": [cell(cell_id) for cell_id in core.ORDER]}


@pytest.fixture
def historical_stop():
    paths = core.ORIGINAL_INPUTS
    return tuple(core.load(paths[key]) for key in ("owned", "stop", "diagnosis"))


def test_actual_stopped_segment_reconstructs_empty_roles_and_six_full_original_previews():
    plan, rows = core.protected_original()
    assert core.first._cell_ids(rows) == ("incumbent_none",)
    hole = rows[0]
    assert hole["status"] == "unscored_source_guard_unknown"
    assert hole["target"] is hole["regression"] is None
    assert hole["formal_attempts"] == 0 and hole["owned_absence_verified"] is False
    assert len(core.first._threads(rows)) == 2
    assert all(role["packet"]["memory_ids"] == [] for role in hole["roles"].values())
    previews = core.verify_original_previews(plan)
    assert [(r["cell_id"], r["role"]) for r in previews] == [
        (cell_id, role) for cell_id in ("candidate_memory", "candidate_none", "incumbent_memory")
        for role in ("implementation", "review")]
    assert [r["packet_bytes"] for r in previews] == [3603, 3603, 0, 0, 3603, 3603]
    assert [len(core.load(r["preview"])["input"].encode()) for r in previews] == [13250, 13337, 9598, 9685, 8388, 8475]
    assert len({r["effective_stdin_sha256"] for r in previews}) == 6


def test_actual_partial_science_keeps_formal_missing_and_separate_public_counts():
    old = core.ORIGINAL_INPUTS
    science = core.verify_partial_science(old["partial"], old["partial_root_read"])
    assert science["formal"]["formal_attempts"] == 0
    assert science["formal"]["T"] is science["formal"]["R"] is None
    assert science["publication_registered_validation"] == {
        "registered_checks": 3, "runs": 7, "proven_pairs": 2, "unknown_pairs": 1}
    with pytest.raises(ValueError, match="exact unscored assessment"):
        core.verify_partial_science(old["partial"], old["scope_root_read"])


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(round_number=42),
    lambda d: d["cells"].reverse(),
    lambda d: d["cells"].pop(0),
    lambda d: d["cells"].append(cell("incumbent_none")),
    lambda d: d["cells"][1].update(protocol="incumbent"),
    lambda d: d["cells"][3].update(arm="none"),
])
def test_original_slot_coordinates_cannot_be_reordered_expanded_or_retagged(original_plan, mutate):
    assert core.first._cell_ids(core.suffix_cells(original_plan)) == (
        "candidate_memory", "candidate_none", "incumbent_memory")
    mutate(original_plan)
    with pytest.raises(ValueError, match="condition order"):
        core.suffix_cells(original_plan)


def test_actual_scoped_absence_is_distinct_from_original_outer_false(historical_stop):
    owned, stop, diagnosis = historical_stop
    observed = stop["registered_prefix_observations"]
    top = {"controller": 87109, "awake_helper": 87642, "caffeinate": 87643}
    core.validate_partial_owned(owned, observed, diagnosis, top)
    assert stop["verified_registered_absence"] is False
    assert stop["active_or_partial_cleanup_unverified"] is True
    assert len(owned["registered_partial_checker_queries"]) == 14


@pytest.mark.parametrize("mutate", [
    lambda d: d["registered_partial_checker_queries"].pop(),
    lambda d: d["registered_partial_checker_queries"].__setitem__(0, d["registered_partial_checker_queries"][1]),
    lambda d: d["registered_partial_checker_queries"][0].update(id=19999999),
    lambda d: d["registered_partial_checker_queries"][0].update(result="EPERM"),
    lambda d: d["registered_partial_checker_queries"][0].update(absent=False),
    lambda d: d["exact_saved_workspace_queries"][0].update(result="EACCES"),
    lambda d: d["exact_saved_workspace_queries"][0].update(exact_recorded_owned_path="/not-recorded"),
    lambda d: d.update(native_pid_independent_query="VERIFIED_ALL"),
    lambda d: d["original_flags_unchanged"].update(verified_registered_absence=True),
    lambda d: d.update(continuation_authorized_by_this_artifact=True),
])
def test_known_owned_gate_refuses_partial_extra_or_fabricated_evidence(historical_stop, mutate):
    owned, stop, diagnosis = historical_stop
    mutate(owned)
    with pytest.raises(ValueError, match="bounded"):
        core.validate_partial_owned(owned, stop["registered_prefix_observations"], diagnosis,
                                    {"controller": 87109, "awake_helper": 87642, "caffeinate": 87643})


@pytest.mark.parametrize("change", ["extra_checker", "missing_top", "permission_denied", "outer_global"])
def test_empty_prefix_top_only_is_fail_closed(historical_stop, change):
    owned, stop, diagnosis = historical_stop
    prefix = stop["registered_prefix_observations"]
    if change == "extra_checker":
        prefix["checker_queries"].append({"unrelated": True})
    elif change == "missing_top":
        prefix["top_pid_queries"].pop()
    elif change == "permission_denied":
        prefix["top_pid_queries"][0]["result"] = "EPERM"
    else:
        prefix["global_resource_enumeration"] = True
    with pytest.raises(ValueError, match="empty prefix"):
        core.validate_partial_owned(owned, prefix, diagnosis,
                                    {"controller": 87109, "awake_helper": 87642, "caffeinate": 87643})


@pytest.mark.parametrize("mutation", [
    lambda d: d["cells"].reverse(),
    lambda d: d["cells"].pop(),
    lambda d: d["cells"].insert(0, score("incumbent_none")),
    lambda d: d["cells"][0].update(directory="/wrong/epoch"),
    lambda d: d["cells"][0].update(regression=1),
    lambda d: d["cells"][0].update(target=1),
    lambda d: d["cells"][0].update(status="budget_unknown", target=True, regression=None),
    lambda d: d["cells"][0].update(status="scored", owned_absence_verified=False),
    lambda d: d["cells"][1].update(credit_stop=True),
    lambda d: d.update(production_promoted=True),
    lambda d: d.update(active_or_partial_cell="candidate_memory"),
])
def test_completed_suffix_cannot_seal_an_unqualified_result(suffix_admission, mutation):
    doc = terminal([score(cell_id) for cell_id in core.SUFFIX_ORDER])
    mutation(doc)
    with pytest.raises(ValueError):
        core.suffix_results(doc, suffix_admission)


@pytest.mark.parametrize("regression", [None, False, True])
def test_completed_suffix_accepts_clean_budget_unknown_and_observational_regression(suffix_admission, regression):
    rows = [score("candidate_memory", True, regression),
            score("candidate_none", None, None, state="budget_unknown"), score("incumbent_memory", False, regression)]
    assert core.suffix_results(terminal(rows), suffix_admission) == rows


def test_new_stop_cannot_be_reused_as_a_complete_or_out_of_order_suffix(suffix_admission):
    rows = [score("candidate_memory")]
    doc = terminal(rows, status="stopped_execution_exception", active="candidate_none", error="LearningProductionSourceError")
    with pytest.raises(ValueError, match="stopped suffix"):
        core.suffix_results(doc, suffix_admission)
    assert core.suffix_results(doc, suffix_admission, allow_stopped=True) == rows
    doc["active_or_partial_cell"] = "incumbent_memory"
    with pytest.raises(ValueError, match="skip"):
        core.suffix_results(doc, suffix_admission, allow_stopped=True)


@pytest.mark.parametrize("args", [(397, 794, 3), (197, 394, 3)])
def test_actual_physical_capacity_accepts_exact_terminal_bound(args):
    core.check_capacity(*args)


@pytest.mark.parametrize("args", [(398, 796, 3), (399, 801, 1), (197, 395, 3), (True, 0, 3), (197, 394, 0)])
def test_budget_does_not_confuse_physical_role_and_boolean_counts(args):
    with pytest.raises(ValueError, match="budget"):
        core.check_capacity(*args)


def test_history_cannot_reuse_a_role_or_make_the_original_hole_scored():
    previous = {thread(number) for number in range(480)}
    counts = core.load(core.ORIGINAL_INPUTS["engineering"])["current_actual_accounting"]
    hole = {**score(core.HOLE, None, None, state=core.UNSCORED),
            "roles": {"implementation": {"thread_sha256s": [thread(480)]},
                      "review": {"thread_sha256s": [thread(481)]}}}
    assert core.bind_history_prefix(previous, [hole], counts) == previous | {thread(480), thread(481)}
    repeated = deepcopy(hole)
    repeated["roles"]["review"]["thread_sha256s"] = [thread(17)]
    with pytest.raises(ValueError, match="reused"):
        core.bind_history_prefix(previous, [repeated], counts)
    with pytest.raises(ValueError, match="accounting"):
        core.bind_history_prefix(previous, [{**hole, "status": "scored", "target": False}], counts)


def test_candidate_pair_can_be_known_while_original_hole_blocks_adoption():
    targets = dict(zip(core.ORDER, (None, True, False, False), strict=True))
    outcome = fourcell._decisions(
        [{"cell_id": cell_id, "state": core.UNSCORED if value is None else "scored", "target": value}
         for cell_id, value in targets.items()], closure_verified=True, controller_status="completed")
    assert outcome["protocol_development_decision"] == "inconclusive"
    assert outcome["candidate_memory_vs_none"] == "candidate_card_gain"
    rows = [score(cell_id, value, None, state=core.UNSCORED if value is None else "scored")
            for cell_id, value in targets.items()]
    observed = {"protocol_adoption": "inconclusive", "memory_benefit": "gain", "targets": targets,
                "all_four_T_known": False, "regression_used_for_adoption": False, "production_promoted": False}
    assert core.protected_decision(rows, lambda _: observed) == observed
    with pytest.raises(ValueError, match="missing T"):
        core.protected_decision(rows, lambda _: {**observed, "protocol_adoption": "adopt_development_candidate"})
    with pytest.raises(ValueError, match="cannot acquire a score"):
        core.protected_decision([score(core.HOLE, False), *rows[1:]], lambda _: observed)


def test_old_historical_stitches_keep_their_own_epoch_and_r50_uses_only_canonical_new_stitch(monkeypatch):
    canonical = object()
    old = []
    monkeypatch.setattr(core, "verified_stitch", lambda: canonical)
    monkeypatch.setattr(core.fourth, "history_round", lambda *a, **kw: old.append((a, kw)) or "old")
    assert core.history_round(core.ROUND_DIR, 50, None) is canonical
    for number in (19, 23, 24, 42, 49, 51):
        path = core.CAMPAIGN / "rounds" / f"round-{number:03d}"
        assert core.history_round(path, number, None) == "old"
    assert [args[1] for args, _ in old] == [19, 23, 24, 42, 49, 51]
    with pytest.raises(ValueError, match="another coordinate"):
        core.history_round(core.ROUND_DIR.parent / "round-049", 50, None)


def test_reporting_ordinary_51_requires_exact_r50_predecessor():
    inc = ref("frozen-incumbent")
    predecessor = SimpleNamespace(closed_ref=ref("r50-stitch"), closure_ref=ref("r50-suffix-closure"),
                                  plan={"protocols": {"incumbent": inc}})
    plan = {"round_number": 51, "previous_completed": predecessor.closed_ref,
            "previous_external_closure": predecessor.closure_ref, "protocols": {"incumbent": inc}}
    proposal = {"round": 51, "source_previous_closed": predecessor.closed_ref,
                "source_previous_external_closure": predecessor.closure_ref}
    report.validate_predecessor(plan, proposal, predecessor)
    with pytest.raises(ValueError, match="sealed"):
        report.validate_predecessor(plan, {**proposal, "source_previous_closed": core.ORIGINAL_INPUTS["closed"]}, predecessor)


@pytest.mark.parametrize("stop_index,stop_kind", [(None, None), (0, "credit"), (1, "guard"), (2, "credit")])
def test_explicit_native_controller_registers_only_original_suffix_and_stops_immediately(
        monkeypatch, tmp_path, stop_index, stop_kind):
    base = tmp_path / "execution-001"
    monkeypatch.setattr(core, "SUFFIX", base)
    monkeypatch.setattr(core, "absolute", Path)
    monkeypatch.setattr(core, "_directory_unstarted", lambda path: not Path(path).exists())
    monkeypatch.setattr(core, "_require_no_forbidden_suffix_paths", lambda: None)
    monkeypatch.setattr(core.second, "_verify_future_empty", lambda number: None)
    monkeypatch.setattr(core, "_verify_lease", lambda *refs: None)
    monkeypatch.setattr(core, "_verify", lambda *args: None)
    monkeypatch.setattr(core, "verify_go", lambda *args: ref("go"))
    monkeypatch.setattr(core, "verify_freeze", lambda *args: {"auxiliary_sources": {str(core.GUARD_SOURCE): "a" * 64}})
    monkeypatch.setattr(core, "verify_original_previews", lambda *args: [])
    monkeypatch.setattr(core, "file_ref", lambda path: ref(str(path)))
    monkeypatch.setattr(core, "load", lambda immutable, path=None: json.loads(path.read_text()) if path else {})
    monkeypatch.setattr(core, "expected_cell_request", lambda planned: {"cell": planned["cell_id"]})
    original = {"round_number": 50, "cells": [cell(cell_id) for cell_id in core.ORDER],
                "environment": ref("current-environment"), "environment_origin": ref("origin-environment")}
    initial = {thread(number) for number in range(480)}
    before = [{**score(core.HOLE, None, None, state=core.UNSCORED),
               "roles": {"implementation": {"thread_sha256s": [thread(480)]},
                         "review": {"thread_sha256s": [thread(481)]}}}]
    monkeypatch.setattr(core, "verify_admission", lambda: (ref("admission"),
                        {"plan": ref(str(core.PLAN)), "source_freeze": ref("freeze")}, original, before))
    monkeypatch.setattr(core, "prefix_threads", lambda: initial | {thread(480), thread(481)})
    monkeypatch.setattr(core.fourth, "native_epoch", lambda *args: (
        lambda proposal: (None, initial), lambda doc: ({}, {}, None, None), None))
    monkeypatch.setattr(core.first, "guard_diagnostic", lambda *a, **kw: (None, "none"))
    monkeypatch.setattr(core.first, "cell_identity", lambda plan, row: row["cell_id"])
    monkeypatch.setattr(core.first, "_verify_scored_binding",
                        lambda root, row: (root / "cells" / row["cell_id"] / "xarray" / row["arm"] / "request.json").read_bytes())
    monkeypatch.setattr(core, "write_new", lambda path, value: Path(path).write_text(json.dumps(value)))

    class NativeStop(Exception):
        pass

    class LearningProductionSourceError(Exception):
        pass

    calls, lanes = [], []

    @contextmanager
    def lock(path):
        lanes.append(path)
        try:
            yield
        finally:
            assert lanes.pop() == path

    def new_output(path):
        Path(path).mkdir()
        return Path(path)

    def decide(rows):
        targets = dict.fromkeys(core.ORDER)
        targets.update({row["cell_id"]: row["target"] for row in rows})
        return {"protocol_adoption": "inconclusive", "targets": targets, "all_four_T_known": False,
                "regression_used_for_adoption": False, "production_promoted": False, "memory_benefit": "unknown"}

    runner = SimpleNamespace(prior=SimpleNamespace(
        base=SimpleNamespace(GUARD=tmp_path / "guard", NativeStop=NativeStop, _ACTIVE_PROCESSES=[],
                             _now=lambda: "fixture", _progress=lambda *a, **kw: None),
        repo_pair=SimpleNamespace(_new_output=new_output), _lock=lock, decide=decide))
    monkeypatch.setattr(core.first, "_native", lambda: runner)
    monkeypatch.setattr(core, "_credit_open", lambda _: None)

    isolate = core.isolated

    def scoped_arm(campaign, freeze, lease):
        def arm(plan, frozen, proposal, spec, question, current, root, threads):
            assert lanes == [tmp_path / "guard", tmp_path / "guard" / "campaign"]
            directory = root / "cells" / current["cell_id"] / "xarray" / current["arm"]
            directory.mkdir(parents=True)
            (directory / "request.json").write_text(json.dumps({"cell": current["cell_id"]}))
            calls.append(current["cell_id"])
            lease()
            if stop_index == len(calls) - 1:
                if stop_kind == "guard":
                    raise LearningProductionSourceError()
                raise NativeStop("stopped_credit_exhausted")
            lease()
            return score(current["cell_id"])
        return arm

    def bind(function, **changes):
        return scoped_arm if function is core.second._scoped_arm else isolate(function, **changes)

    monkeypatch.setattr(core, "isolated", bind)
    assert core.run_suffix(ref(str(core.PLAN))["sha256"], ref("go")["sha256"]) == int(stop_index is not None)
    assert calls == list(core.SUFFIX_ORDER if stop_index is None else core.SUFFIX_ORDER[:stop_index + 1])
    doc = json.loads((base / "closed.json").read_text())
    assert doc["status"] == {None: "completed", "credit": "stopped_credit_exhausted",
                             "guard": "stopped_execution_exception"}[stop_kind]
    assert doc["error_type"] == ("LearningProductionSourceError" if stop_kind == "guard" else None)
    assert doc["active_or_partial_cell"] == (None if stop_index is None else core.SUFFIX_ORDER[stop_index])
    assert doc["controller_os_wait"] == "external_observer_required"
    with pytest.raises(ValueError, match="cannot be resumed"):
        core.run_suffix(ref(str(core.PLAN))["sha256"], ref("go")["sha256"])


def test_dispatch_rejects_bad_plan_pin_before_any_history_native_or_new_output(monkeypatch):
    monkeypatch.setattr(core, "_directory_unstarted", lambda path: True)
    monkeypatch.setattr(core, "verify_admission", lambda: ({}, {"plan": ref("plan")}, {}, []))

    def unexpected(*args):
        pytest.fail("bad plan pin reached another gate")

    monkeypatch.setattr(core, "verify_go", unexpected)
    monkeypatch.setattr(core, "prefix_threads", unexpected)
    monkeypatch.setattr(core.first, "_native", unexpected)
    with pytest.raises(ValueError, match="wrong suffix plan pin"):
        core.run_suffix("wrong", "go")


@pytest.fixture
def prelaunch_metadata(monkeypatch):
    def local(name):
        return ref(str(core.EPOCH / name))

    names = {"plan": ref(str(core.PLAN)), "source_freeze": ref(str(core.FREEZE)),
             "unit_green": local("unit-green-001.json"), "metadata_green": local("metadata-green-001.json"),
             "independent_review": local("independent-prelaunch-review-001.json"),
             "independent_static_review": ref(str(core.STATIC_REVIEW))}
    admission_ref = ref(str(core.ADMISSION))
    admission = {key: names[key] for key in ("plan", "source_freeze")}
    admission.update(partial_science=core.ORIGINAL_INPUTS["partial"],
                     partial_science_root_readback=core.ORIGINAL_INPUTS["partial_root_read"])
    new = {str(path): ref(str(path))["sha256"] for path in core.SOURCE_PATHS}
    observer = ref(str(core.second.SOURCE_SET))
    paid = {**new, observer["path"]: observer["sha256"]}
    unit_source = ref(str(core.UNIT_SOURCE))
    go = {"schema": core.SCHEMAS["launch-go"], "issuer": "/root", "status": "READY_FOR_SINGLE_RUN",
          "admission": admission_ref, "suffix_order": list(core.SUFFIX_ORDER),
          "green_evidence": ref(str(core.GREEN)), **names}
    green = {"schema": core.SCHEMAS["prelaunch-green"], "status": "verified_local_prelaunch_green",
             "issuer": "/root", "unit_source": unit_source, "observer_source": observer, **names}
    static = {"schema": "personal-memory/prompt-rsi-r50-source-test-independent-static-review/v1",
              "status": "STATIC_VERIFIED_SOURCE_AND_TESTS_ONLY", "issuer": "/root/fresh_applicability_review",
              "native_dispatch_authorized": False, "unit_source": unit_source, "new_source_sha256": new}
    identity = {key: names[key] for key in ("plan", "source_freeze")}
    actual_tool_wait = {"issuer": "/root", "provider_Docker_eval_or_auth_calls": 0, "actual_os_exit": 0,
                        "tool_wait": {"kind": "session_exit", "session": 123, "completion_chunk_id": "abcdef"}}
    previews = [{"opaque_exact_mock_preview": n} for n in range(6)]
    unit = {"schema": core.SCHEMAS["unit-green"], "status": "verified_provider_free_unit_green",
            "selection": "entire_explicit_test_module", "unit_source": unit_source, "tests_passed": 1,
            "tests_failed": 0, "tests_errors": 0, "tests_skipped": 0,
            "actual_output_refs": {name: local(name) for name in ("stdout", "stderr", "junit")},
            **identity, **actual_tool_wait}
    meta = {"schema": core.SCHEMAS["metadata-green"], "status": "verified_exact_prelaunch_metadata",
            "original_plan": core.ORIGINAL_INPUTS["plan"], "previous_threads_checked": 482,
            "cold_and_warm_raw_replay_verified": True, "full_previews": previews,
            "paid_source_count": 22, "archive_count": 22, **identity, **actual_tool_wait}
    review = {"schema": core.SCHEMAS["independent-review"], "status": "verified_independent_dispatch_scope",
              "issuer": "/root/fresh_applicability_review", "admission": admission_ref,
              "unit_green": names["unit_green"], "metadata_green": names["metadata_green"],
              "only_original_unstarted_cell_ids": list(core.SUFFIX_ORDER),
              "partial_science": admission["partial_science"],
              "partial_science_root_readback": admission["partial_science_root_readback"], **identity}
    documents = {"go": go, "green": green, "static": static, "unit": unit, "meta": meta, "review": review}
    refs = {str(core.GO): go, str(core.GREEN): green, str(core.STATIC_REVIEW): static,
            names["unit_green"]["path"]: unit, names["metadata_green"]["path"]: meta,
            names["independent_review"]["path"]: review, str(core.FREEZE): {"paid_sources": paid},
            str(core.PLAN): {"full_previews": previews}}
    monkeypatch.setattr(core, "load", lambda note, path=None: refs[note["path"]])
    monkeypatch.setattr(core, "_verify", lambda note, path=None: path)
    monkeypatch.setattr(report.display, "authorization", lambda note: {})
    return documents, admission_ref, admission


def test_go_accepts_a_complete_synthetic_proof_without_materializing_any_artifact(prelaunch_metadata):
    _, admission_ref, admission = prelaunch_metadata
    requested = ref(str(core.GO))
    assert core.verify_go(requested["sha256"], admission_ref, admission) == requested


@pytest.mark.parametrize("key,values", [
    ("go", {"issuer": "/root/cl_public"}),
    ("go", {"suffix_order": ["candidate_memory", "incumbent_memory", "candidate_none"]}),
    ("go", {"admission": {"path": "another-admission", "sha256": "0" * 64}}),
    ("static", {"native_dispatch_authorized": True}),
    ("static", {"new_source_sha256": {}}),
    ("unit", {"tests_failed": 1}),
    ("unit", {"tests_skipped": 1}),
    ("unit", {"actual_os_exit": 1}),
    ("unit", {"actual_output_refs": {}}),
    ("meta", {"paid_source_count": 20}),
    ("meta", {"archive_count": 21}),
    ("meta", {"previous_threads_checked": 480}),
    ("meta", {"cold_and_warm_raw_replay_verified": False}),
    ("meta", {"full_previews": []}),
    ("meta", {"provider_Docker_eval_or_auth_calls": 1}),
    ("review", {"only_original_unstarted_cell_ids": ["incumbent_none"]}),
    ("review", {"partial_science": None}),
])
def test_go_refuses_forged_scope_inherited_epoch_or_incomplete_checks(prelaunch_metadata, key, values):
    docs, admission_ref, admission = prelaunch_metadata
    docs[key].update(values)
    with pytest.raises(ValueError):
        core.verify_go(ref(str(core.GO))["sha256"], admission_ref, admission)


@pytest.mark.parametrize("blocked_index", [None, 0, 28, 49, 50])
def test_credit_markers_cover_all_ordinary_rounds_and_previous_suffixes(monkeypatch, blocked_index):
    class StickyCredit(Exception):
        pass

    historical = [core.absolute(core.CAMPAIGN / "rounds" / f"round-{number:03d}" / "execution-001")
                  for number in range(1, 51)]
    historical.append(core.absolute(core.SUFFIX))
    calls = []
    monkeypatch.setattr(core.fourth, "_credit_open", lambda campaign: [campaign._credit_open(p) for p in historical[:42]])

    def observe_path(path):
        calls.append(path)
        if blocked_index is not None and path == historical[blocked_index]:
            raise StickyCredit(path)

    campaign = SimpleNamespace(_credit_open=observe_path)
    if blocked_index is None:
        core._credit_open(campaign)
        assert calls == historical
    else:
        with pytest.raises(StickyCredit):
            core._credit_open(campaign)
        assert calls == historical[:blocked_index + 1]


@pytest.mark.parametrize("bad", [False, True])
def test_report_audit_uses_relative_pins_and_absolute_native_audit(monkeypatch, bad):
    # Existing metadata provides an actual ordinary directory for the coordinate check.
    monkeypatch.setattr(core, "SUFFIX", core.ORIGINAL)
    plan = {"round_number": 50, "cells": [cell(cell_id) for cell_id in core.ORDER]}
    rows = [score(cell_id) for cell_id in core.SUFFIX_ORDER]
    if bad:
        rows[0], rows[1] = rows[1], rows[0]
    seen = []
    monkeypatch.setattr(report.display, "inspect_proposal", lambda *args: ({}, {"candidate": "candidate", "incumbent": ""}))
    monkeypatch.setattr(core.first, "_verify_scored_binding", lambda path, row: seen.append(("pin", path, row["cell_id"])))

    def verify(path, planned, row, plan_path, original, protocol, threads):
        assert path.is_absolute() and plan_path.is_absolute() and planned["cell_id"] == row["cell_id"]
        assert protocol == ("candidate" if planned["protocol"] == "candidate" else "")
        threads.add(sha256(row["cell_id"].encode()).hexdigest())
        seen.append(("audit", path, row["cell_id"]))
        return [], []

    monkeypatch.setattr(report.close.previous, "_audit_cell", verify)
    if bad:
        with pytest.raises(ValueError, match="declared position"):
            report._accepted_suffix_rows(core.absolute(core.SUFFIX), rows, plan, set())
        assert seen == []
    else:
        threads = set()
        assert report._accepted_suffix_rows(core.absolute(core.SUFFIX), rows, plan, threads) == ([], [], rows)
        assert len(threads) == 3
        assert seen == [entry for cell_id in core.SUFFIX_ORDER
                        for entry in (("pin", core.SUFFIX, cell_id), ("audit", core.absolute(core.SUFFIX), cell_id))]


def test_original_stop_is_not_reclassified_when_only_an_older_stitch_exists(monkeypatch):
    rows = [{"round": 1, "status": "two_segment_cells_closed"},
            {"round": 2, "status": "reported_stopped"}]

    def classify(eligible, previous_closed, previous_proof, incumbent, tested):
        assert [row["status"] for row in eligible] == ["four_cells_closed", "reported_stopped"]
        return "STOPPED_INFRASTRUCTURE", eligible[:1], eligible[1], None

    monkeypatch.setattr(report.display, "_classify", classify)
    status, settled, stopped, adopted = report._classify_with_stitches(rows, "a", "b", "c", set(), {1})
    assert status == "STOPPED_INFRASTRUCTURE" and settled == rows[:1] and stopped == rows[1] and adopted is None
    assert rows[0]["status"] == "two_segment_cells_closed"


@pytest.mark.parametrize("memory,none,expected", [
    (True, False, "gain"), (False, True, "reverse"), (True, True, "tie"), (False, False, "tie"),
    (None, False, "unknown"), (True, None, "unknown"),
])
def test_partial_reporting_preserves_only_independently_observed_candidate_contrasts(memory, none, expected):
    assert report._partial_candidate_benefit({"incumbent_none": None,
                                            "candidate_memory": memory, "candidate_none": none}) == expected


def test_stopped_suffix_display_carries_accepted_two_candidate_contrast_and_active_cleanup(monkeypatch):
    monkeypatch.setattr(core, "load", lambda ref: {"rule_id": "test", "dimension": "test"})
    hole = {**score(core.HOLE, None, None, state=core.UNSCORED), "roles": {}}
    partial = {"status": "reported_stopped_suffix", "controller_status": "stopped_execution_exception",
               "credit": {"state": "not_confirmed"}, "active_or_partial_cell": "incumbent_memory",
               "active_or_partial_cleanup_unverified": True, "cells": [
                   {"cell_id": "candidate_memory", "state": "scored", "target": True, "regression": False, "roles": {}},
                   {"cell_id": "candidate_none", "state": "scored", "target": False, "regression": True, "roles": {}},
               ]}
    stopped = report._original_stopped_row({"status": "reported_stopped"},
                                           {"proposal": ref("proposal")}, [hole], partial)
    assert stopped["status"] == "reported_stopped"
    assert stopped["protocol_adoption"] == "inconclusive" and stopped["memory_benefit"] == "gain"
    assert stopped["T"] == {"incumbent_none": None, "candidate_memory": True, "candidate_none": False}
    assert stopped["active_or_partial_cell"] == "incumbent_memory"
    assert stopped["active_or_partial_cleanup_unverified"] is True
    assert stopped["original_outer_flags_unchanged"] == {"active_or_partial_cleanup_unverified": True,
                                                         "verified_registered_absence": False}
