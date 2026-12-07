import csv
from hashlib import sha256
import io
import json

import pytest

from tools.personal_memory import mechanism_campaign_reporting as reporting
from tools.personal_memory import prompt_campaign_awake as awake
from tools.personal_memory import prompt_campaign_close as close


def test_first_additional_round_uses_old_round_ten():
    assert reporting.predecessor_directory(1) == reporting.FIRST_CAMPAIGN / "rounds/round-010/execution-001"
    assert reporting.predecessor_directory(2) == reporting.CAMPAIGN / "rounds/round-001/execution-001"


def test_proposal_path_accepts_only_exact_same_round_revisions():
    number = "round-001"
    round_dir = reporting.CAMPAIGN / "rounds" / number
    source = reporting.CAMPAIGN / "proposals" / number
    pin = "a" * 64
    for folder, revision in ((source, 1), (source / "revision-002", 2), (source / "revision-999", 999)):
        proposal = folder / "proposal.json"
        assert reporting._proposal_source(round_dir, {"path": str(proposal.relative_to(reporting.ROOT)),
                                                       "sha256": pin}) == (proposal, revision)
    for folder in (source / "revision-001", source / "revision-1000", source.parent / "round-002/revision-002",
                   source / "revision-002/../revision-003"):
        with pytest.raises(ValueError):
            reporting._proposal_source(round_dir, {"path": str(folder / "proposal.json"), "sha256": pin})
    with pytest.raises(ValueError):
        reporting.ten._same_ref({"path": str(source / "candidate.txt"), "sha256": pin},
                                source / "revision-002/candidate.txt")


def test_awake_requires_actual_request_pid_and_plan_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(awake, "ROOT", tmp_path)
    folder = tmp_path / "round-001"
    plan = folder / "prepare-001/plan.json"
    plan.parent.mkdir(parents=True)
    plan.write_bytes(b"{}\n")
    plan_pin = sha256(plan.read_bytes()).hexdigest()
    raw = json.dumps({"schema": awake.previous.REQUEST_SCHEMA, "os_pid": 1234,
                      "plan_path": str(plan.relative_to(tmp_path)), "plan_sha256": plan_pin}).encode()
    pin = sha256(raw).hexdigest()
    request = folder / "request.json"
    request.write_bytes(raw)
    with request.open("rb") as stream:
        assert awake._verify_registration(stream, 1234, pin, folder) == plan_pin
    with request.open("rb") as stream, pytest.raises(ValueError, match="request digest"):
        awake._verify_registration(stream, 1234, "0" * 64, folder)
    with request.open("rb") as stream, pytest.raises(ValueError, match="PID differs"):
        awake._verify_registration(stream, 1235, pin, folder)
    plan.write_bytes(b"{}")
    with request.open("rb") as stream, pytest.raises(ValueError, match="plan digest"):
        awake._verify_registration(stream, 1234, pin, folder)


def test_close_requires_two_actual_os_waits_and_eperm_remains_unverified(monkeypatch):
    with pytest.raises(ValueError, match="actually observed"):
        close._waits(9001, 0, 9002, None)
    with pytest.raises(ValueError, match="distinct"):
        close._waits(9001, 0, 9001, 0)
    assert close._waits(9001, 1, 9002, 0)["controller_os_exit"] == 1

    def denied(pid, signal):
        raise PermissionError(pid, signal)

    def unexpected(name):
        raise AssertionError(f"attempted to query {name} without verified top exit")

    monkeypatch.setattr(close.previous.os, "kill", denied)
    monkeypatch.setattr(close.previous, "_container", unexpected)
    absent, rows = close._query_owned({"controller": 92900}, [], [{"name": "registered_test_container"}])
    assert absent is False and rows[0]["result"] == "EPERM" and rows[0]["absent"] is False


def test_close_rejects_changed_launch_helper_before_confirmation(tmp_path, monkeypatch):
    folder = tmp_path / "round-001"
    folder.mkdir()
    path = folder / "launch-go.json"
    source = tmp_path / "helper.py"
    source.write_text("active_verifier = 1\n")
    plan_path = folder / "prepare-001/plan.json"
    helper_path = source.name
    digest = "b" * 64
    auth = {"completed_predecessor_seal": {"path": "old-seal.json", "sha256": digest}}
    plan = {"authorization": {"path": "authorization.json", "sha256": digest},
            "proposal": {"path": "proposal.json", "sha256": digest},
            "source_pins": {"native_source.py": digest},
            "previous_external_closure": {"path": "older-closure.json", "sha256": digest}}
    go = {"schema": "prompt-rsi-extended-launch-go/v1", "status": "READY_FOR_SINGLE_RUN",
          "round": 1, "global_round": 11, "authorization": plan["authorization"], "proposal": plan["proposal"],
          "plan_path": str(plan_path), "plan_sha256": digest, "source_pins": plan["source_pins"],
          "new_provider_calls_before_launch": 0, "predecessor_actual_external_closure": plan["previous_external_closure"],
          "operational_helper_sha256": {helper_path: sha256(source.read_bytes()).hexdigest()}}
    raw = json.dumps(go).encode()
    path.write_bytes(raw)
    source.write_text("active_verifier = 2\n")
    monkeypatch.setattr(close.previous, "ROOT", tmp_path)
    monkeypatch.setattr(close, "HELPER_FILES", {helper_path})
    monkeypatch.setattr(close, "PAID_FILES", {"native_source.py"})
    with pytest.raises(ValueError, match="raw SHA-256 differs for helper.py"):
        close._check_go(folder, 1, path, sha256(raw).hexdigest(), plan_path, plan, digest, auth)


def _completed(number, adoption="retain_incumbent"):
    return {"round": number, "status": "four_cells_closed", "protocol_adoption": adoption,
            "T": {"incumbent_none": False, "candidate_memory": True, "candidate_none": False,
                  "incumbent_memory": adoption != "adopt_development_candidate"},
            "R": {cell: True for cell in reporting.CELL_ORDER},
            "previous_closed_sha256": f"closed-{number - 1}",
            "previous_controller_closure_sha256": f"proof-{number - 1}",
            "closed_sha256": f"closed-{number}", "controller_closure_sha256": f"proof-{number}",
            "protocol_sha256": {"incumbent": "incumbent", "candidate": f"candidate-{number}"}}


def test_card_gain_alone_keeps_search_open_but_four_known_rule_gain_stops():
    first = _completed(1)
    assert reporting._pair_counts([first])["card_candidate"]["gain"] == 1
    args = ("closed-0", "proof-0", "incumbent")
    assert reporting._classify([first], *args, set())[0] == "INCOMPLETE"
    second = _completed(2, "adopt_development_candidate")
    assert reporting._classify([first, second], *args, set())[0] == "STOPPED_FIRST_VERIFIED_T_PROTOCOL_GAIN"
    with pytest.raises(ValueError, match="stop policy"):
        reporting._classify([first, second, _completed(3)], *args, set())


def test_added_round_cap_keeps_idle_results_empty():
    args = ("closed-0", "proof-0", "incumbent")
    full = [_completed(number) for number in range(1, 101)]
    assert reporting._classify(full, *args, set())[0] == "COMPLETE_100_ADDITIONAL_ROUNDS"
    assert reporting._classify(full[:-1], *args, set())[0] == "INCOMPLETE"
    row = {"round": 1, "global_round": 11, "status": "running_or_unclosed", "T": {}, "R": {}}
    summary = {"status": "INCOMPLETE", "independently_closed_rounds": 0, "all_four_T_known_rounds": 0,
               "formal_scored_cells": 0, "paired_T": None, "stopped_round": None}
    result = reporting._render([row], summary)
    assert len(list(csv.DictReader(io.StringIO(result["cells.csv"])))) == 0
    assert json.loads(result["report.json"])["paired_T"] is None
