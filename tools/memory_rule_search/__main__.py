"""CLI for a measured, resumable search over v2 selection rules."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sqlite3
import subprocess

from .loop import RuleSearch, canonical, parse_json


def _parser():
    parser = argparse.ArgumentParser(
        prog="python -m tools.memory_rule_search",
        description="Iterate v2 memory selection policies using paired evaluator results.",
    )
    parser.add_argument("--state", required=True, type=Path, help="SQLite round ledger")
    commands = parser.add_subparsers(dest="command", required=True)
    propose = commands.add_parser("propose", help="write a paired evaluation request to stdout")
    propose.add_argument("--suite", required=True, type=Path)
    record = commands.add_parser("record", help="score and record a finished evaluation")
    record.add_argument("--results", required=True, type=Path)
    fail = commands.add_parser("fail", help="close a failed or interrupted evaluation")
    fail.add_argument("--request-sha256", required=True)
    fail.add_argument("--reason", required=True)
    commands.add_parser("status", help="show the current rule and round history")
    run = commands.add_parser("run", help="propose, evaluate and compare successive rules")
    run.add_argument("--suite", required=True, type=Path)
    run.add_argument("--rounds", required=True, type=int)
    run.add_argument("--timeout", type=float, help="optional evaluator timeout per round in seconds")
    run.add_argument(
        "--evaluator", required=True, nargs=argparse.REMAINDER,
        help="trusted executable and arguments; place this option last",
    )
    return parser


def _evaluate(search, proposal, evaluator, timeout):
    request_sha = proposal["request_sha256"]
    try:
        process = subprocess.run(
            evaluator,
            input=canonical(proposal).encode("utf-8") + b"\n",
            stdout=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return search.fail(request_sha, "evaluator_timeout")
    except OSError as exc:
        return search.fail(request_sha, f"evaluator_start_failed: {type(exc).__name__}")
    if process.returncode != 0:
        return search.fail(request_sha, f"evaluator_exit: {process.returncode}")
    try:
        results = parse_json(process.stdout)
        if type(results) is not dict or results.get("request_sha256") != request_sha:
            raise ValueError("evaluator returned a different request digest")
        return search.record(results)
    except (ValueError, RecursionError) as exc:
        return search.fail(request_sha, f"invalid_evaluator_results: {exc}")


def _run(search, suite, args):
    rounds = []
    status = "round_budget_reached"
    pending = None
    for _ in range(args.rounds):
        proposal = search.propose(suite)
        if proposal["status"] != "ready":
            status = proposal["status"]
            if status == "awaiting_results":
                pending = proposal
            break
        verdict = _evaluate(search, proposal, args.evaluator, args.timeout)
        rounds.append({**proposal, "verdict": verdict})
        if verdict["decision"] == "inconclusive":
            status = "inconclusive"
            break
    return {
        "status": status,
        "rounds": rounds,
        "incumbent": search.status()["incumbent"],
        "pending": pending,
    }


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "run" and (
        args.rounds < 1
        or not args.evaluator
        or (args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0))
    ):
        parser.error("run requires positive rounds, an evaluator command and a positive timeout if set")
    try:
        with RuleSearch(args.state) as search:
            if args.command == "status":
                result = search.status()
            elif args.command == "propose":
                result = search.propose(parse_json(args.suite.read_bytes()))
            elif args.command == "record":
                result = search.record(parse_json(args.results.read_bytes()))
            elif args.command == "fail":
                result = search.fail(args.request_sha256, args.reason)
            else:
                result = _run(search, parse_json(args.suite.read_bytes()), args)
    except (ValueError, RecursionError, OSError, sqlite3.Error) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return int(result.get("status") == "inconclusive" or result.get("decision") == "inconclusive")


if __name__ == "__main__":
    raise SystemExit(main())
