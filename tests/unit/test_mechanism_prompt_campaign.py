"""Locally verify the extended RSI guards without launching a model or evaluator."""

from contextlib import nullcontext
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.personal_memory import mechanism_prompt_campaign as campaign
from tools.personal_memory import mechanism_prompt_round as legacy


def _sha(raw):
    return legacy._sha(raw)


def _cells(*, adopt=False, budget_unknown=False):
    rows = [{"cell_id": cell[0], "target": target, "regression": False, "status": "scored",
             "owned_absence_verified": True, "credit_stop": False,
             "roles": {"implementation": {"thread_sha256s": [_sha(cell[0].encode())]}}}
            for cell, target in zip(campaign.CELLS, (False, adopt, False, False), strict=True)]
    if budget_unknown:
        rows[1].update(status="budget_unknown", target=None, regression=None)
    return rows


@pytest.fixture(autouse=True)
def no_io_dispatch(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("unit guards must not invoke a solver, Docker or network")
    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr("socket.socket", forbidden)


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(campaign, "ROOT", tmp_path)

    def write(path, value):
        path = tmp_path / path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps(value, sort_keys=True) + "\n").encode()
        path.write_bytes(payload)
        return campaign._reference(path.relative_to(tmp_path), _sha(payload))

    def read(ref, *, exact=None):
        if exact is not None and ref["path"] != str(exact):
            raise ValueError("fixture pin path differs")
        buf = (tmp_path / ref["path"]).read_bytes()
        if _sha(buf) != ref["sha256"]:
            raise ValueError("fixture raw pin differs")
        return json.loads(buf)

    monkeypatch.setattr(campaign, "_pinned", read)
    origin_candidate = _sha(b"previous origin candidate")
    tenth_candidate = _sha(b"previous tenth round candidate")
    known = {campaign.EMPTY, origin_candidate, tenth_candidate}
    old = campaign.VerifiedRound(
        {"path": "old/closed.json", "sha256": _sha(b"old")},
        {"path": "old/controller-closure.json", "sha256": _sha(b"old independent")},
        {"status": "completed"}, {"protocols": {"incumbent": {"sha256": campaign.EMPTY}}})
    initial_threads = {_sha(b"origin actual"), _sha(b"prior ten actual")}
    monkeypatch.setattr(campaign, "_old_history", lambda: (old, set(initial_threads), set(known)))

    def proposal(number, given, *, candidate=None, incumbent=campaign.EMPTY):
        return {
            "round": number,
            "protocols": {"candidate": {"sha256": candidate or _sha(f"candidate {number}".encode())},
                          "incumbent": {"sha256": incumbent}},
            "source_previous_closed": given.closed_ref,
            "source_previous_external_closure": given.closure_ref,
        }

    def verified(number, given, *, rows=None, waits=None, stopped=False, mutant=None):
        root = campaign._round_path(number)
        execution = root / "execution-001"
        current = proposal(number, given)
        plan = write(root / "prepare-001/plan.json",
                     {"schema": campaign.SCHEMA, "round_number": number, "protocols": current["protocols"],
                      "previous_completed": given.closed_ref, "previous_external_closure": given.closure_ref})
        request = write(execution / "request.json", {"schema": campaign.SCHEMA, "os_pid": 1000,
                                                    "plan_path": plan["path"], "plan_sha256": plan["sha256"]})
        cells = _cells() if rows is None else rows
        raw_closed = {
            "schema": campaign.SCHEMA, "status": "stopped_execution_exception" if stopped else "completed",
            "active_or_partial_cell": "candidate_memory" if stopped else None,
            "error_type": "InjectedStop" if stopped else None, "new_cards_written": 0, "production_promoted": False,
            "plan_sha256": plan["sha256"], "cells": cells, "decision": legacy.decide(cells),
        }
        if mutant:
            mutant(raw_closed)
        closed = write(execution / "closed.json", raw_closed)
        raw_waits = {"controller_exec_session": 2, "controller_os_exit": 0,
                     "awake_exec_session": 3, "awake_helper_os_exit": 0,
                     "controller_os_wait_source": "synthetic actual tool wait"}
        raw_waits.update(waits or {})
        owned = write(execution / "independent-owned-closure.json",
                      {"verified": True, "closed_sha256": closed["sha256"], "request_sha256": request["sha256"],
                       "global_resource_enumeration": False, "permission_denied_counted_as_absent": False,
                       "top_pid_queries": [{"absent": True, "role": role, "pid": 1000 + i, "result": "ESRCH"}
                                           for i, role in enumerate(("controller", "awake_helper", "caffeinate"))],
                       "actual_waits": raw_waits})
        metadata = write(execution / "metadata-final-audit.json",
                         {"closed_sha256": closed["sha256"], "plan_sha256": plan["sha256"]})
        independent = write(execution / "controller-closure.json", {
            "closed_sha256": closed["sha256"], "request_sha256": request["sha256"],
            "plan_path": plan["path"], "plan_sha256": plan["sha256"], "controller_pid": 1000, **raw_waits,
            "caffeinate_os_exit": 0, "independent_pid_query_empty": True, "owned_absence_verified": True,
            "source_and_input_pins_verified": True, "independent_owned_closure_path": owned["path"],
            "independent_owned_closure_sha256": owned["sha256"],
            "metadata_audit_path": metadata["path"], "metadata_audit_sha256": metadata["sha256"],
        })
        write(execution / "close-round-receipt.json",
              {"status": "verified_closed_round", "round": number, "controller_closed": closed,
               "controller_closure": independent, "independent_owned_closure": owned, "metadata_audit": metadata})
        return campaign.VerifiedRound(closed, independent, raw_closed, read(plan))

    return SimpleNamespace(root=tmp_path, write=write, read=read, old=old, known=known,
                           proposal=proposal, verified=verified, initial_threads=initial_threads)


@pytest.mark.parametrize("number", [0, 101, True, "1"])
def test_exact_additional_cap(number):
    with pytest.raises(ValueError, match="100 additional"):
        campaign._round_path(number)


def test_exact_additional_endpoints():
    assert campaign._round_path(1).name == "round-001"
    assert campaign._round_path(100).name == "round-100"


def test_candidate_duplicates_origin_prior_and_incumbent_are_rejected(sandbox):
    for known in sandbox.known:
        with pytest.raises(ValueError, match="repeats a protocol"):
            campaign._history(sandbox.proposal(1, sandbox.old, candidate=known))
    previous, threads = campaign._history_state(sandbox.proposal(1, sandbox.old))
    assert previous == sandbox.old
    assert threads == sandbox.initial_threads


def test_candidate_cannot_skip_past_first_independently_verified_benefit(sandbox):
    previous = sandbox.verified(1, sandbox.old, rows=_cells(adopt=True))
    assert previous.closed["decision"]["protocol_adoption"] == campaign.BENEFIT
    for number in (2, 3, 100):
        with pytest.raises(ValueError, match="formal-T benefit already ended"):
            campaign._history(sandbox.proposal(number, previous))


def test_clean_budget_unknown_remains_inconclusive_without_barring_next_distinct_candidate(sandbox):
    previous = sandbox.verified(1, sandbox.old, rows=_cells(budget_unknown=True))
    assert previous.closed["decision"]["targets"]["candidate_memory"] is None
    assert previous.closed["decision"]["protocol_adoption"] == "inconclusive"
    row, threads = campaign._history_state(sandbox.proposal(2, previous))
    assert row == previous and len(threads) == 6
    same = previous.plan["protocols"]["candidate"]["sha256"]
    with pytest.raises(ValueError, match="repeats a protocol"):
        campaign._history(sandbox.proposal(2, previous, candidate=same))


def test_prior_full_status_cannot_supply_false_adoption_or_unobserved_os_wait(sandbox):
    previous = sandbox.verified(1, sandbox.old, waits={"controller_os_exit": 1})
    with pytest.raises(ValueError, match="OS waits"):
        campaign._history(sandbox.proposal(2, previous))
    previous = sandbox.verified(1, sandbox.old, stopped=True)
    with pytest.raises(ValueError, match="completed controller"):
        campaign._history(sandbox.proposal(2, previous))
    previous = sandbox.verified(1, sandbox.old, mutant=lambda raw: raw.update(decision=legacy.decide(_cells(adopt=True))))
    with pytest.raises(ValueError, match="formal T-only"):
        campaign._history(sandbox.proposal(2, previous))


def test_independent_receipt_and_history_thread_bind_each_earlier_execution(sandbox):
    previous = sandbox.verified(1, sandbox.old)
    execution = campaign._round_path(1) / "execution-001"
    owned_path = sandbox.root / execution / "independent-owned-closure.json"
    raw = json.loads(owned_path.read_bytes())
    raw["actual_waits"]["controller_exec_session"] = 999
    sandbox.write(execution / "independent-owned-closure.json", raw)
    with pytest.raises(ValueError, match="raw pin"):
        campaign._history(sandbox.proposal(2, previous))

    rows = _cells()
    rows[0]["roles"]["implementation"]["thread_sha256s"] = [min(sandbox.initial_threads)]
    previous = sandbox.verified(1, sandbox.old, rows=rows)
    with pytest.raises(ValueError, match="predecessor reused a native thread"):
        campaign._history(sandbox.proposal(2, previous))


def test_legacy_validator_namespace_is_private_and_old_scope_remains_fixed(monkeypatch):
    # This test checks source-roster and namespace isolation, so it needs only a
    # local file to hash in the historical environment entry.
    monkeypatch.setattr(legacy, "ENVIRONMENT", Path(__file__).resolve().relative_to(legacy.ROOT))
    existing = {key: legacy.validate.__globals__[key] for key in
                ("_sources", "_round_path", "_history", "_authority", "validate")}
    source_pins = legacy._sources()
    clone = campaign._legacy_metadata(legacy.validate)
    assert clone.__code__ is legacy.validate.__code__
    assert clone.__globals__ is not legacy.validate.__globals__
    assert clone.__globals__["_history"] is campaign._history
    assert clone.__globals__["_round_path"](100).parts[-3] == campaign.CAMPAIGN.name
    assert all(legacy.validate.__globals__[key] is value for key, value in existing.items())
    assert source_pins == legacy._sources()
    assert len(campaign._sources()) == len(source_pins) + 1
    with pytest.raises(ValueError, match="ten-round"):
        legacy._round_path(100)


def test_test_specific_markers_and_noncanonical_proposal_protocols_are_rejected(sandbox):
    path = campaign.CAMPAIGN / "proposals/round-001/candidate.txt"
    (sandbox.root / path).parent.mkdir(parents=True)
    payload = b"Use xarray in the exact task."
    (sandbox.root / path).write_bytes(payload)
    proposal = sandbox.proposal(1, sandbox.old)
    proposal["protocols"]["candidate"] = {"path": str(path), "sha256": _sha(payload)}

    def reject_special(p, variant):
        assert p is proposal and variant == "candidate"
        raise ValueError("the generic protocol contains a task-specific literal")

    class SafeLegacy:
        _protocol = staticmethod(reject_special)
        _sha = staticmethod(_sha)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(campaign, "prior", SafeLegacy)
        with pytest.raises(ValueError, match="task-specific"):
            campaign._protocol(proposal, "candidate")
        proposal["protocols"]["candidate"]["path"] = str(path.with_name("other.txt"))
        with pytest.raises(ValueError, match="exact local"):
            campaign._protocol(proposal, "candidate")


def test_exact_original_and_versioned_proposals_do_not_share_paths(sandbox):
    original = sandbox.write(campaign._proposal_path(1), {"round": 1})
    revision = sandbox.write(campaign._proposal_path(1, 2), {"round": 1, "revision": 2})
    assert campaign._read_proposal(original, round_number=1) == {"round": 1}
    assert campaign._read_proposal(revision, round_number=1) == {"round": 1, "revision": 2}
    with pytest.raises(ValueError, match="frozen identity"):
        campaign._read_proposal(revision, round_number=2)
    mislabeled = sandbox.write(campaign._proposal_path(2, 2), {"round": 1, "revision": 2})
    with pytest.raises(ValueError, match="frozen identity"):
        campaign._read_proposal(mislabeled)
    with pytest.raises(ValueError, match="exact proposal path"):
        campaign._read_proposal({"path": str(campaign.CAMPAIGN / "../other/proposal.json"), "sha256": "0" * 64})
    with pytest.raises(ValueError, match="revision must be an integer"):
        campaign._proposal_path(1, True)


def test_revision_protocols_cannot_mix_or_enter_through_a_symlink(sandbox, monkeypatch):
    original = campaign._proposal_path(1).with_name("candidate.txt")
    revised = campaign._proposal_path(1, 2).with_name("candidate.txt")
    (sandbox.root / revised.parent).mkdir(parents=True)
    payload = b"One newly revised public verification rule."
    (sandbox.root / original).write_bytes(payload)
    (sandbox.root / revised).write_bytes(payload)
    proposal = {"round": 1, "revision": 2, "protocols": {
        "candidate": {"path": str(revised), "sha256": _sha(payload)},
    }}
    inert = SimpleNamespace(_sha=_sha, _protocol=lambda _p, _s: payload.decode())
    monkeypatch.setattr(campaign, "prior", inert)
    assert campaign._protocol(proposal, "candidate") == payload.decode()
    proposal["protocols"]["candidate"]["path"] = str(original)
    with pytest.raises(ValueError, match="exact local"):
        campaign._protocol(proposal, "candidate")
    (sandbox.root / revised).unlink()
    (sandbox.root / revised).symlink_to(sandbox.root / original)
    proposal["protocols"]["candidate"]["path"] = str(revised)
    with pytest.raises(ValueError, match="canonical ordinary"):
        campaign._protocol(proposal, "candidate")


@pytest.fixture
def local_runner(sandbox, monkeypatch):
    root = sandbox.root
    guard = root / campaign.ARTIFACTS / "dispatch-guard"
    guard.mkdir(parents=True)

    def write_absolute(path, data):
        return sandbox.write(Path(path).relative_to(root), data)

    def new_output(path):
        path.mkdir(parents=True, exist_ok=False)
        return path

    inert = SimpleNamespace(
        _sha=_sha, _lock=lambda _: nullcontext(), _write=write_absolute, decide=legacy.decide,
        repo_pair=SimpleNamespace(_new_output=new_output),
        base=SimpleNamespace(GUARD=guard, NativeStop=legacy.base.NativeStop,
                             _now=lambda: "synthetic", _progress=lambda *_a, **_k: None, _ACTIVE_PROCESSES=[]),
    )
    monkeypatch.setattr(campaign, "prior", inert)
    scope = campaign._round_path(1)
    plan = {"round_number": 1, "cells": [{"cell_id": a, "protocol": b, "arm": c} for a, b, c in campaign.CELLS]}
    plan_ref = sandbox.write(scope / "prepare-001/plan.json", plan)
    proposal = sandbox.proposal(1, sandbox.old)
    monkeypatch.setattr(campaign, "validate", lambda _: ({}, proposal, None, "public question"))
    return SimpleNamespace(plan_ref=plan_ref, plan=plan, dispatch=guard,
                           output=root / scope / "execution-001",
                           run=lambda pin=campaign.AUTHORIZATION_SHA: campaign.run(
                               root / plan_ref["path"], plan_ref["sha256"], root / scope / "execution-001", pin))


def test_confirmed_sticky_credit_blocks_before_new_registration(local_runner):
    (local_runner.dispatch / "credit-stop.json").write_text("{}")
    with pytest.raises(legacy.base.NativeStop, match="stopped_credit_exhausted"):
        local_runner.run()
    assert not local_runner.output.exists()


def test_campaign_sticky_credit_blocks_before_new_registration(local_runner, sandbox):
    sandbox.write(campaign.CAMPAIGN / "credit-stop.json", {})
    with pytest.raises(legacy.base.NativeStop, match="stopped_credit_exhausted"):
        local_runner.run()
    assert not local_runner.output.exists()


def test_false_auth_or_existing_partial_cannot_open_a_second_execution(local_runner):
    with pytest.raises(ValueError, match="exact new authorization SHA"):
        local_runner.run("0" * 64)
    assert not local_runner.output.exists()
    local_runner.output.mkdir()
    with pytest.raises(ValueError, match="partial round"):
        local_runner.run()


def test_earlier_partial_directory_also_blocks_preparation(local_runner, sandbox, monkeypatch):
    monkeypatch.setattr(campaign, "_authority", lambda _ref: {})
    auth = sandbox.write(campaign.AUTHORIZATION, {})
    proposal = sandbox.write(campaign._proposal_path(1), {"round": 1})
    local_runner.output.mkdir()
    output = sandbox.root / campaign._round_path(1) / "prepare-002"
    with pytest.raises(ValueError, match="partial round"):
        campaign.prepare(sandbox.root / auth["path"], campaign.AUTHORIZATION_SHA,
                         sandbox.root / proposal["path"], output)
    assert not output.exists()


@pytest.mark.parametrize("cause, expected",
                         [("confirmed_credit", "stopped_credit_exhausted"), ("plan_drift", "stopped_execution_exception")])
def test_stop_on_first_observed_fault_never_launches_later_cells(local_runner, sandbox, monkeypatch, cause, expected):
    played = []

    def fake_arm(plan, _frozen, _proposal, _spec, _question, cell, root, threads):
        assert len(threads) == 2 and plan == local_runner.plan
        played.append(cell["cell_id"])
        if cause == "confirmed_credit":
            (root / "credit-stop.json").write_text("{}")
        else:
            sandbox.write(local_runner.plan_ref["path"], {**plan, "an_unpinned_change": True})
        return _cells()[0]

    monkeypatch.setattr(campaign, "_arm", fake_arm)
    assert local_runner.run() == 1
    assert played == ["incumbent_none"]
    closed = json.loads((local_runner.output / "closed.json").read_bytes())
    assert closed["status"] == expected and closed["decision"]["protocol_adoption"] == "inconclusive"
    assert closed["active_or_partial_cell"] is None and len(closed["cells"]) == 1
