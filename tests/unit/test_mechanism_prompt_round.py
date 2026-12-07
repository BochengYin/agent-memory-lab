"""Synthetic, on-disk RSI history transitions; no solver or evaluator calls."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.personal_memory import mechanism_prompt_round as rounds
from tools.personal_memory.mechanism_search_bindings import SearchBindings


def _sha(raw):
    return sha256(raw).hexdigest()


def _cells(*, adopt=False, budget_unknown=False):
    values = (False, adopt, False, False)
    rows = [{"cell_id": cell[0], "target": value, "regression": True,
             "status": "scored", "owned_absence_verified": True, "credit_stop": False}
            for cell, value in zip(rounds.CELLS, values, strict=True)]
    if budget_unknown:
        rows[1].update(status="budget_unknown", target=None)
    return rows


@pytest.fixture(autouse=True)
def forbid_execution(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("state fixtures cannot launch providers or evaluators")
    monkeypatch.setattr("subprocess.Popen", forbidden)
    monkeypatch.setattr("socket.socket", forbidden)


@pytest.fixture
def campaign(tmp_path, monkeypatch):
    monkeypatch.setattr(rounds, "ROOT", tmp_path)
    monkeypatch.setattr(rounds.base.repo_pair_absence, "ARTIFACT_ROOT",
                        tmp_path / "artifacts/memory-rule-search")

    def write(relative, document):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = (json.dumps(document, sort_keys=True) + "\n").encode()
        path.write_bytes(raw)
        return {"path": str(relative), "sha256": _sha(raw)}

    def protocol(text, label):
        relative = rounds.CAMPAIGN / "proposals" / label
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return {"path": str(relative), "sha256": _sha(text.encode())}

    empty = protocol("", "empty.txt")
    first = protocol("Check the public contract at the API boundary.", "first.txt")
    second = protocol("Review an independently justified public counterexample.", "second.txt")
    third = protocol("Preserve unresolved failures and their original evidence.", "third.txt")
    card = {"card_path": "artifacts/memory-rule-search/toy/card.json",
            "card_raw_sha256": _sha(b"original card"), "memory_id": "toy-original",
            "card_content_sha256": _sha(b"content"), "source_task_id": "exp-6461"}

    def closed_history(number, incumbent, candidate, rows=None, status="completed",
                       decision=None):
        rows = _cells() if rows is None else rows
        directory = (rounds.ORIGIN if number == 0 else rounds._round_path(number)) / "execution-001"
        plan_ref = write((rounds.ORIGIN / "prepare-002/plan.json" if number == 0 else
                          rounds._round_path(number) / "prepare-001/plan.json"),
                         {"round_number": number, "protocols": {
                             "incumbent": incumbent, "candidate": candidate},
                          "original_card": card})
        request_ref = write(directory / "request.json", {"plan_path": plan_ref["path"],
                                                         "plan_sha256": plan_ref["sha256"]})
        closure = {"status": status, "cells": rows,
                   "plan_sha256": plan_ref["sha256"],
                   "decision": rounds.decide(rows) if decision is None else decision}
        closed_ref = write(directory / "closed.json", closure)
        external_ref = write(directory / "controller-closure.json", {
            "controller_os_exit": 0, "owned_absence_verified": True,
            "independent_pid_query_empty": True, "closed_sha256": closed_ref["sha256"],
            "request_sha256": request_ref["sha256"], "plan_sha256": plan_ref["sha256"]})
        return SimpleNamespace(closed_ref=closed_ref, external_ref=external_ref,
                               closed=closure, plan_ref=plan_ref)

    origin = closed_history(0, empty, first)
    monkeypatch.setattr(rounds, "ORIGIN_PLAN_SHA", origin.plan_ref["sha256"])

    def proposal(number, previous, incumbent, candidate=third):
        return {"schema": "personal-memory/prompt-rsi-proposal/v1", "round": number,
                "protocols": {"incumbent": incumbent, "candidate": candidate},
                "source_previous_closed": previous.closed_ref,
                "source_previous_external_closure": previous.external_ref,
                "original_card": deepcopy(card)}

    return SimpleNamespace(root=tmp_path, write=write, empty=empty, first=first,
                           second=second, third=third, card=card, origin=origin,
                           closed_history=closed_history, proposal=proposal)


@pytest.mark.parametrize("number", [0, 11, True, "1"])
def test_round_outside_exact_ten_integer_slots_is_rejected(number):
    with pytest.raises(ValueError, match="ten-round"):
        rounds._round_path(number)


@pytest.mark.parametrize("adopt", [False, True])
def test_incumbent_follows_fresh_previous_target_decision(campaign, adopt):
    previous = campaign.closed_history(1, campaign.empty, campaign.first,
                                       rows=_cells(adopt=adopt))
    expected = campaign.first if adopt else campaign.empty
    proposal = campaign.proposal(2, previous, expected)
    assert rounds._history(proposal) == previous.closed
    proposal["protocols"]["incumbent"] = campaign.empty if adopt else campaign.first
    with pytest.raises(ValueError, match="incumbent"):
        rounds._history(proposal)


def test_clean_budget_unknown_retains_incumbent_without_becoming_target_fail(campaign):
    previous = campaign.closed_history(1, campaign.empty, campaign.first,
                                       rows=_cells(budget_unknown=True))
    assert previous.closed["decision"]["targets"]["candidate_memory"] is None
    assert previous.closed["decision"]["protocol_adoption"] == "inconclusive"
    assert rounds._history(campaign.proposal(2, previous, campaign.empty)) == previous.closed


@pytest.mark.parametrize("status", ["stopped_credit_exhausted", "stopped_execution_exception"])
def test_stopped_predecessor_cannot_enter_a_new_round(campaign, status):
    previous = campaign.closed_history(1, campaign.empty, campaign.first, status=status)
    with pytest.raises(ValueError):
        rounds._history(campaign.proposal(2, previous, campaign.empty))


@pytest.mark.parametrize("mutation", ["unscored", "credit", "partial", "scored_unknown",
                                     "scored_credit", "unowned", "dirty_budget"])
def test_completed_label_cannot_hide_an_invalid_previous_round(campaign, mutation):
    rows = _cells()
    if mutation == "unscored":
        rows[1].update(status="unscored", target=None)
    elif mutation == "credit":
        rows[1].update(status="credit_stop", target=None, credit_stop=True)
    elif mutation == "partial":
        rows.pop()
    elif mutation == "scored_unknown":
        rows[1]["target"] = None
    elif mutation == "scored_credit":
        rows[1]["credit_stop"] = True
    elif mutation == "unowned":
        rows[1]["owned_absence_verified"] = False
    else:
        rows[1].update(status="budget_unknown", target=None, owned_absence_verified=False)
    previous = campaign.closed_history(1, campaign.empty, campaign.first, rows=rows)
    with pytest.raises(ValueError):
        rounds._history(campaign.proposal(2, previous, campaign.empty))


def test_prior_adoption_claim_must_equal_decision_computed_from_actual_cells(campaign):
    fabricated = rounds.decide(_cells(adopt=True))
    previous = campaign.closed_history(1, campaign.empty, campaign.first,
                                       rows=_cells(adopt=False), decision=fabricated)
    with pytest.raises(ValueError):
        rounds._history(campaign.proposal(2, previous, campaign.first))


def test_predecessor_must_be_immediate_and_independently_bound(campaign):
    previous = campaign.closed_history(1, campaign.empty, campaign.first)
    proposal = campaign.proposal(2, previous, campaign.empty)
    proposal["source_previous_closed"] = campaign.origin.closed_ref
    with pytest.raises(ValueError, match="immediately"):
        rounds._history(proposal)
    proposal = campaign.proposal(2, previous, campaign.empty)
    path = campaign.root / previous.external_ref["path"]
    document = json.loads(path.read_bytes())
    document["closed_sha256"] = "0" * 64
    proposal["source_previous_external_closure"] = campaign.write(
        previous.external_ref["path"], document)
    with pytest.raises(ValueError):
        rounds._history(proposal)


def test_identical_or_previously_tested_candidate_is_rejected(campaign):
    previous = campaign.closed_history(1, campaign.empty, campaign.first)
    with pytest.raises(ValueError, match="differ"):
        rounds._history(campaign.proposal(2, previous, campaign.empty, campaign.empty))
    with pytest.raises(ValueError, match="previously"):
        rounds._history(campaign.proposal(2, previous, campaign.empty, campaign.first))
    previous = campaign.closed_history(2, campaign.empty, campaign.second)
    with pytest.raises(ValueError, match="previously"):
        rounds._history(campaign.proposal(3, previous, campaign.empty, campaign.first))


def test_source_card_byte_swap_is_rejected_before_card_parsing(campaign):
    path = campaign.root / campaign.card["card_path"]
    path.parent.mkdir(parents=True)
    path.write_bytes(b"substituted card")
    with pytest.raises(ValueError, match="card bytes changed"):
        rounds._selection({"original_card": campaign.card}, "public toy task", "memory")


def test_prepare_rejects_a_different_card_even_when_proposal_pins_are_consistent(campaign, monkeypatch):
    authority = campaign.write(rounds.AUTHORIZATION, {
        "schema": "personal-memory/prompt-rsi-ten-authorization/v1", "approved": True,
        "provider": "codex", "round_limit": 10, "cells_per_round": 4})
    monkeypatch.setattr(rounds, "AUTHORIZATION_SHA", authority["sha256"])
    proposal = campaign.proposal(1, campaign.origin, campaign.empty)
    proposal["original_card"]["memory_id"] = "substituted-source-card"
    ref = campaign.write(rounds.CAMPAIGN / "proposals/round-001/proposal.json", proposal)
    with pytest.raises(ValueError, match="original card"):
        rounds.prepare(campaign.root / authority["path"], campaign.root / ref["path"],
                       campaign.root / rounds._round_path(1) / "prepare-001")


def test_started_round_cannot_be_prepared_again(campaign, monkeypatch):
    authority = campaign.write(rounds.AUTHORIZATION, {
        "schema": "personal-memory/prompt-rsi-ten-authorization/v1", "approved": True,
        "provider": "codex", "round_limit": 10, "cells_per_round": 4})
    monkeypatch.setattr(rounds, "AUTHORIZATION_SHA", authority["sha256"])
    proposal = campaign.proposal(1, campaign.origin, campaign.empty)
    ref = campaign.write(rounds.CAMPAIGN / "proposals/round-001/proposal.json", proposal)
    campaign.write(rounds._round_path(1) / "execution-001/request.json", {"started": True})
    with pytest.raises(ValueError, match="retried"):
        rounds.prepare(campaign.root / authority["path"], campaign.root / ref["path"],
                       campaign.root / rounds._round_path(1) / "prepare-002")


def test_per_condition_protocol_pin_reaches_both_actual_renderers_without_changing_memory(tmp_path):
    manifest = tmp_path / "environment.json"
    manifest.write_text(json.dumps({"schema": "personal-memory/xarray-solver-environment/v1",
                                    "python_path": "/usr/bin/python3"}))
    body = "Verify the complete result against public evidence.\n"
    original = SearchBindings("", tmp_path / "old/validation", _sha(b""), manifest)
    candidate = SearchBindings(body, tmp_path / "new/validation", _sha(body.encode()), manifest)
    memory = "ORIGINAL PUBLIC SOURCE MEMORY\n"
    for role in ("implementation", "review"):
        before = original.role_prompt("PUBLIC TASK", role, memory)
        after = candidate.role_prompt("PUBLIC TASK", role, memory)
        assert after.endswith(memory) and before.endswith(memory)
        assert body in after and body not in before
        assert _sha(after.encode()) != _sha(before.encode())
        assert original.role_prompt("PUBLIC TASK", role, "").endswith("PUBLIC TASK")
    with pytest.raises(ValueError, match="SHA-256"):
        SearchBindings(body, tmp_path / "bad/validation", _sha(b"other bytes"), manifest)
