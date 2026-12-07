"""Persist and compare successive versions of the v2 retrieval policy."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from .metrics import evaluate_results
from .selector import BASELINE_POLICY, neighbors

SUITE_SCHEMA = "memory-rule-search.suite/v1"
REQUEST_SCHEMA = "memory-rule-search.request/v1"

_HYPOTHESES = {
    "min_concept_matches": (
        "Changing the minimum overlap may reduce weak matches or recover useful cards."
    ),
    "max_cards": "Changing the card limit may improve the amount of relevant context delivered.",
    "tie_break": "Changing the tie order may make equally matched lessons more useful.",
}


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def parse_json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    result = json.loads(raw, object_pairs_hook=unique)
    canonical(result)  # Reject non-finite numbers, including overflowed exponents.
    return result


def validate_suite(suite):
    if (
        type(suite) is not dict
        or set(suite) != {"schema", "case_ids", "setup"}
        or suite["schema"] != SUITE_SCHEMA
        or type(suite["setup"]) is not dict
        or not suite["setup"]
    ):
        raise ValueError("suite requires schema, case_ids and a nonempty setup object")
    cases = suite["case_ids"]
    if (
        type(cases) is not list
        or not cases
        or any(type(case) is not str or not case.strip() for case in cases)
        or len(set(cases)) != len(cases)
    ):
        raise ValueError("suite case_ids must be nonempty, distinct strings")


def policy_ref(policy):
    return {"policy": policy, "sha256": digest(policy)}


class RuleSearch:
    """One pending round per ledger. A promotion starts from measured paired results."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS rounds (
                    number INTEGER PRIMARY KEY,
                    suite_sha256 TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL UNIQUE,
                    request TEXT NOT NULL,
                    results TEXT,
                    verdict TEXT,
                    promoted INTEGER NOT NULL DEFAULT 0
                )"""
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS measured_runs (run_id TEXT PRIMARY KEY)"
            )
        except BaseException:
            self.db.close()
            raise
        return self

    def __exit__(self, *_):
        self.db.close()

    def _incumbent(self):
        row = self.db.execute(
            "SELECT request FROM rounds WHERE promoted = 1 ORDER BY number DESC LIMIT 1"
        ).fetchone()
        return json.loads(row["request"])["candidate"] if row else policy_ref(dict(BASELINE_POLICY))

    def propose(self, suite):
        """Seal a new comparison, or return the existing pending request."""
        validate_suite(suite)
        suite_sha = digest(suite)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            pending = self.db.execute(
                "SELECT * FROM rounds WHERE verdict IS NULL ORDER BY number DESC LIMIT 1"
            ).fetchone()
            if pending is not None:
                if pending["suite_sha256"] != suite_sha:
                    raise ValueError("a round for another suite is awaiting results")
                return {
                    "status": "awaiting_results",
                    "request": json.loads(pending["request"]),
                    "request_sha256": pending["request_sha256"],
                }

            incumbent = self._incumbent()
            seen = {incumbent["sha256"]}
            previous = self.db.execute(
                "SELECT request FROM rounds WHERE suite_sha256 = ?", (suite_sha,)
            )
            for row in previous:
                request = json.loads(row["request"])
                seen.update(request[arm]["sha256"] for arm in ("incumbent", "candidate"))
            policy = incumbent["policy"]
            candidate = next((p for p in neighbors(policy) if digest(p) not in seen), None)
            if candidate is None:
                return {"status": "exhausted", "incumbent": incumbent}

            field = next(key for key in policy if policy[key] != candidate[key])
            number = self.db.execute("SELECT COUNT(*) + 1 FROM rounds").fetchone()[0]
            request = {
                "schema": REQUEST_SCHEMA,
                "round": number,
                "suite_sha256": suite_sha,
                "case_ids": suite["case_ids"],
                "setup": suite["setup"],
                "incumbent": incumbent,
                "candidate": policy_ref(candidate),
                "change": {"field": field, "from": policy[field], "to": candidate[field]},
                "hypothesis": _HYPOTHESES[field],
            }
            request_sha = digest(request)
            self.db.execute(
                "INSERT INTO rounds (number, suite_sha256, request_sha256, request) VALUES (?, ?, ?, ?)",
                (number, suite_sha, request_sha, canonical(request)),
            )
            return {"status": "ready", "request": request, "request_sha256": request_sha}

    def record(self, results):
        """Bind results to the exact request; identical submissions are idempotent."""
        if type(results) is not dict or type(results.get("request_sha256")) is not str:
            raise ValueError("results require an exact request_sha256")
        request_sha = results["request_sha256"]
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._round(request_sha)
            raw = canonical(results)
            if row["verdict"] is not None:
                if row["results"] != raw:
                    raise ValueError("round already closed with different results")
                return json.loads(row["verdict"])
            verdict = evaluate_results(json.loads(row["request"]), request_sha, results)
            run_ids = [
                (pair[arm]["run_id"],)
                for pair in results["rows"]
                for arm in ("incumbent", "candidate")
            ]
            try:
                self.db.executemany("INSERT INTO measured_runs (run_id) VALUES (?)", run_ids)
            except sqlite3.IntegrityError as exc:
                raise ValueError("a measured run is already recorded in the ledger") from exc
            self._finish(request_sha, verdict, raw)
            return verdict

    def fail(self, request_sha256, reason):
        """Close an interrupted evaluation without turning it into test failures."""
        if type(reason) is not str or not reason.strip():
            raise ValueError("an evaluation failure requires a reason")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._round(request_sha256)
            if row["verdict"] is not None:
                raise ValueError("round already closed")
            verdict = {"decision": "inconclusive", "reason": reason, "metrics": None}
            self._finish(request_sha256, verdict, None)
            return verdict

    def _round(self, request_sha256):
        row = self.db.execute(
            "SELECT * FROM rounds WHERE request_sha256 = ?", (request_sha256,)
        ).fetchone()
        if row is None:
            raise ValueError("unknown request_sha256")
        return row

    def _finish(self, request_sha, verdict, results):
        self.db.execute(
            "UPDATE rounds SET results = ?, verdict = ?, promoted = ? WHERE request_sha256 = ?",
            (results, canonical(verdict), int(verdict["decision"] == "promoted"), request_sha),
        )

    def status(self):
        """Return the active rule and prior proposals, decisions and metrics."""
        self.db.execute("BEGIN")
        with self.db:
            rounds = [
                {
                    "request": json.loads(row["request"]),
                    "request_sha256": row["request_sha256"],
                    "verdict": json.loads(row["verdict"]) if row["verdict"] is not None else None,
                }
                for row in self.db.execute("SELECT * FROM rounds ORDER BY number")
            ]
            return {"incumbent": self._incumbent(), "rounds": rounds}
