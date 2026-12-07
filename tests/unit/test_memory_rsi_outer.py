"""Contract tests for the outer optimizer's real subprocess and ledger path."""

import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import pytest

from tools.memory_rule_search.loop import SUITE_SCHEMA
from tools.memory_rule_search.outer import (
    _run_evaluator, active_policy, evolve, outer_status, resolve_pending,
)
from tools.memory_rule_search.policy import BASE_POLICY


EVALUATOR = r"""
import json
import sys

envelope = json.load(sys.stdin)
request, sha = envelope['request'], envelope['request_sha256']
with open(sys.argv[1], 'a', encoding='utf-8') as trace:
    trace.write(request['stage'] + ':' + ','.join(request['case_ids']) + '\n')
rows = []
for case in request['case_ids']:
    row = {'case_id': case}
    for arm in ('incumbent', 'candidate'):
        row[arm] = {
            'policy_sha256': request[arm]['sha256'], 'run_id': sha + ':' + case + ':' + arm,
            'target': arm == 'candidate', 'regression': arm == 'incumbent' or case != 'gate-r-loss',
            'tokens': 10, 'elapsed_seconds': 0.01,
        }
    rows.append(row)
print(json.dumps({'schema': 'memory-rule-search.results/v1', 'request_sha256': sha, 'rows': rows}))
"""


def _config(tmp_path: Path):
    evaluator = tmp_path / "evaluator.py"
    evaluator.write_text(EVALUATOR)
    log = tmp_path / "calls.txt"

    def spec(case):
        return {
            "suite": {"schema": SUITE_SCHEMA, "case_ids": [case], "setup": {"kind": "test-fixture"}},
            "command": [sys.executable, "-B", str(evaluator), str(log)],
            "timeout_seconds": 5,
        }

    config = {
        "schema": "memory-rule-search.campaign/v1", "initial_policy": dict(BASE_POLICY),
        "initial_feedback": {"misses": 1}, "candidates_per_round": 1,
        "development": spec("development"), "confirmation": [spec("gate-r-loss"), spec("gate-proof")],
        "inputs": [{"path": str(evaluator), "sha256": hashlib.sha256(evaluator.read_bytes()).hexdigest()}],
    }
    return config, log


def test_fresh_confirmation_blocks_regression_and_only_promotes_proven_candidate(tmp_path, monkeypatch):
    config, log = _config(tmp_path)
    state = tmp_path / "rounds.sqlite3"

    def proposer(policy, feedback, tried, *, limit):
        threshold = 2 + len(feedback["history"])
        return [{"policy": {**policy, "min_concept_matches": threshold}, "changes": [],
                 "reason": "try a stricter threshold", "prediction": "less noise"}]

    monkeypatch.setattr("tools.memory_rule_search.outer.propose", proposer)
    first = evolve(state, config, 1)
    assert first["rounds"][0]["decision"] == "retained"
    assert first["rounds"][0]["reason"] == "per_case_regression_loss"
    assert active_policy(state)["policy"] == BASE_POLICY

    second = evolve(state, config, 2)
    assert second["rounds"][1]["decision"] == "promoted"
    assert active_policy(state)["policy"]["min_concept_matches"] == 3
    assert outer_status(state)["open_trials"] == []
    assert evolve(state, config, 2)["rounds"] == second["rounds"]
    assert log.read_text().splitlines() == [
        "development:development", "confirmation:gate-r-loss",
        "development:development", "confirmation:gate-proof",
    ]


def test_confirmation_cannot_reuse_development_cases(tmp_path):
    config, log = _config(tmp_path)
    config["confirmation"][0]["suite"]["case_ids"] = ["development"]
    with pytest.raises(ValueError, match="disjoint"):
        evolve(tmp_path / "rounds.sqlite3", config, 1)
    assert not log.exists()


def test_evaluator_timeout_allows_owned_child_cleanup(tmp_path):
    marker = tmp_path / "closed"
    evaluator = tmp_path / "wait.py"
    evaluator.write_text(
        "from pathlib import Path\nimport signal, sys, time\n"
        "def close(*_):\n"
        "    Path(sys.argv[1]).write_text('cleaned')\n"
        "    raise SystemExit(0)\n"
        "signal.signal(signal.SIGTERM, close)\n"
        "sys.stdin.read()\n"
        "time.sleep(10)\n"
    )
    spec = {"command": [sys.executable, "-B", str(evaluator), str(marker)], "timeout_seconds": 0.6}
    outcome, runs = _run_evaluator(spec, {}, "unused")
    assert outcome["verdict"]["reason"] == "evaluator_timeout"
    assert not runs
    assert marker.read_text() == "cleaned"


def test_closed_failure_can_be_skipped_without_counting_as_evaluated(tmp_path):
    config, _ = _config(tmp_path)
    config["confirmation"] = None
    config["development"]["command"] = [sys.executable, "-c", "raise SystemExit(4)"]
    state = tmp_path / "rounds.sqlite3"
    stopped = evolve(state, config, 1)
    sha = stopped["stopped_trial"]["request"]
    assert evolve(state, config, 1)["stopped_trial"]["request"] == sha
    assert resolve_pending(state, request_sha=sha, reason="evaluator exit verified")["status"] == "inconclusive"
    assert outer_status(state)["evaluated_round_count"] == 0
    next_run = evolve(state, config, 1)
    assert next_run["stopped_trial"]["round"] == 2
    assert next_run["stopped_trial"]["request"] != sha


def test_changed_input_after_execution_cannot_promote(tmp_path):
    config, _ = _config(tmp_path)
    config["confirmation"] = None
    pinned = tmp_path / "pinned.txt"
    pinned.write_text("stable")
    config["inputs"].append(
        {"path": str(pinned), "sha256": hashlib.sha256(pinned.read_bytes()).hexdigest()}
    )
    config["development"]["command"] = [
        sys.executable, "-c", f"from pathlib import Path; Path({str(pinned)!r}).write_text('changed')",
    ]
    state = tmp_path / "rounds.sqlite3"
    result = evolve(state, config, 1)
    assert result["status"] == "inconclusive"
    assert result["incumbent"]["policy"] == BASE_POLICY
    assert result["evaluated_round_count"] == 0


def test_reconciliation_uses_exact_measured_result_without_relaunch(tmp_path):
    config, _ = _config(tmp_path)
    config["confirmation"] = None
    config["development"]["command"] = [sys.executable, "-c", "raise SystemExit(4)"]
    state = tmp_path / "rounds.sqlite3"
    stopped = evolve(state, config, 1)
    sha = stopped["stopped_trial"]["request"]
    with sqlite3.connect(state) as db:
        raw = db.execute("SELECT request FROM outer_trials WHERE request_sha256 = ?", (sha,)).fetchone()[0]
    request = json.loads(raw)
    pair = {"case_id": "development"}
    for arm in ("incumbent", "candidate"):
        pair[arm] = {
            "policy_sha256": request[arm]["sha256"], "run_id": f"recovered-{arm}",
            "target": arm == "candidate", "regression": True, "tokens": 10, "elapsed_seconds": 0.01,
        }
    results = {"schema": "memory-rule-search.results/v1", "request_sha256": sha, "rows": [pair]}
    assert resolve_pending(state, results=results)["verdict"]["decision"] == "promoted"
    with sqlite3.connect(state) as db:
        assert db.execute("SELECT action FROM outer_dispositions").fetchall() == [("reconciled",)]
    assert evolve(state, config, 1)["rounds"][0]["decision"] == "promoted"
