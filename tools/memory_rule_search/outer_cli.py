"""Run and inspect a multi-component memory-rule campaign."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3

from .loop import parse_json
from .outer import active_policy, evolve, outer_status, resolve_pending


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path, help="campaign SQLite ledger")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run tournaments and save each comparison")
    run.add_argument("--campaign", required=True, type=Path)
    run.add_argument("--rounds", required=True, type=int, help="total closed rounds, including earlier runs")
    commands.add_parser("status", help="read the ledger without launching an evaluator")
    commands.add_parser("policy", help="export the current confirmation-bound runtime policy")
    reconcile = commands.add_parser("reconcile", help="import terminal results without re-running an evaluator")
    reconcile.add_argument("--results", required=True, type=Path)
    abandon = commands.add_parser("abandon", help="close a terminal inconclusive round and retain the policy")
    abandon.add_argument("--request-sha256", required=True)
    abandon.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            result = evolve(args.state, parse_json(args.campaign.read_bytes()), args.rounds)
        elif args.command == "policy":
            result = active_policy(args.state)
        elif args.command == "reconcile":
            result = resolve_pending(args.state, results=parse_json(args.results.read_bytes()))
        elif args.command == "abandon":
            result = resolve_pending(args.state, request_sha=args.request_sha256, reason=args.reason)
        else:
            result = outer_status(args.state)
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    return int(result.get("status") == "inconclusive")


if __name__ == "__main__":
    raise SystemExit(main())
