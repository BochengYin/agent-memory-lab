"""Independently test the winner of a completed development campaign."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sqlite3
import sys

from .loop import REQUEST_SCHEMA, SUITE_SCHEMA, canonical, digest, parse_json, validate_suite
from .native_eval import validate_campaign
from .outer import _run_evaluator, outer_status


def _write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        stream.write(canonical(value) + "\n")


def confirm(development, config_path, output):
    """Lock the replay winner, execute a new native comparison and record its verdict."""
    state = outer_status(development)
    closed_rounds = state["evaluated_round_count"]
    if state["mode"] != "development_only" or state["pending"] or not closed_rounds:
        raise ValueError("a closed development-only campaign is required")
    baseline = state["rounds"][0]["incumbent_before"]
    winner = state["incumbent"]
    if winner == baseline:
        raise ValueError("development produced no distinct winner")
    raw = config_path.read_bytes()
    config = validate_campaign(parse_json(raw))
    config_sha = hashlib.sha256(raw).hexdigest()
    cases = [case["case_id"] for case in config["cases"]]
    previously_scored = {
        row["case_id"] for report in state["rounds"] for trial in report["candidates"]
        for evaluated in (trial["development"],) if evaluated and evaluated["results"]
        for row in evaluated["results"]["rows"]
    }
    if previously_scored.intersection(cases):
        raise ValueError("confirmation reused a development case")
    setup = {**config["setup"], "native_campaign_sha256": config_sha}
    suite = {"schema": SUITE_SCHEMA, "case_ids": cases, "setup": setup}
    validate_suite(suite)
    changes = [
        {"field": name, "from": baseline["policy"][name], "to": value}
        for name, value in sorted(winner["policy"].items()) if baseline["policy"][name] != value
    ]
    unsupported = set(setup.get("unsupported_policy_fields", []))
    if unsupported.intersection(change["field"] for change in changes):
        raise ValueError("this confirmation evaluator cannot measure a changed field")
    request = {
        "schema": REQUEST_SCHEMA, "stage": "confirmation", "round": closed_rounds,
        "campaign_sha256": state["campaign_sha256"], "suite_sha256": digest(suite),
        "case_ids": cases, "setup": setup, "incumbent": baseline, "candidate": winner,
        "change": changes,
        "hypothesis": "The frozen development winner improves code outcomes or preserves them at lower cost.",
    }
    request_sha = digest(request)
    output.mkdir(parents=True, exist_ok=False)
    _write(output / "request.json", {"status": "ready", "request": request, "request_sha256": request_sha})
    native = config["native"]
    timeout = 2 * len(cases) * (native["shared_seconds"] + 2 * native["checker_seconds"]) + 120
    module = "tools.memory_rule_search.native_eval"
    if setup.get("backend") == "ollama-loopback-v1":
        module = "tools.memory_rule_search.ollama_eval"
        timeout += setup["local_ollama"]["load_timeout_seconds"]
    invocation = {
        "command": [sys.executable, "-B", "-m", module,
                    "--config", str(config_path), "--config-sha256", config_sha],
        "timeout_seconds": timeout,
    }
    outcome, _ = _run_evaluator(invocation, request, request_sha)
    evidence = Path(config["output_root"]) / request_sha / "evidence.json"
    evidence_ref = None
    if outcome["results"] is not None:
        try:
            evidence_raw = evidence.read_bytes()
            identity = parse_json(evidence_raw)
            if (
                identity["request_sha256"] != request_sha or identity["campaign_sha256"] != config_sha
                or identity["results_sha256"] != digest(outcome["results"])
            ):
                raise ValueError("native evidence identity differs")
            evidence_ref = {"path": str(evidence), "sha256": hashlib.sha256(evidence_raw).hexdigest()}
        except (OSError, KeyError, ValueError, TypeError):
            outcome["verdict"] = {"decision": "inconclusive", "reason": "native_evidence_missing", "metrics": None}
    adopted = outcome["verdict"]["decision"] == "promoted"
    report = {
        "schema": "memory-rule-search.independent-confirmation/v1", "request_sha256": request_sha,
        "development_campaign_sha256": state["campaign_sha256"], "development_rounds": closed_rounds,
        "native_campaign_sha256": config_sha, "native_evidence": evidence_ref,
        "policy_before": baseline, "proposed_policy": winner, "policy_after": winner if adopted else baseline,
        "outcome": outcome,
    }
    _write(output / "receipt.json", report)
    if adopted:
        _write(output / "adopted-policy.json", winner)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--development-state", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = confirm(args.development_state, args.config, args.output)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    print(canonical(report))
    return int(report["outcome"]["verdict"]["decision"] == "inconclusive")


if __name__ == "__main__":
    raise SystemExit(main())
