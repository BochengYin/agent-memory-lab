"""Persistent, evidence-driven tournaments over versioned memory policies."""

from __future__ import annotations

from contextlib import closing, contextmanager
import fcntl
import hashlib
import math
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import threading

from .loop import REQUEST_SCHEMA, canonical, digest, parse_json, policy_ref, validate_suite
from .metrics import evaluate_results
from .policy import validate_policy
from .proposer import propose

CAMPAIGN_SCHEMA = "memory-rule-search.campaign/v1"


def validate_campaign(config):
    fields = {
        "schema", "initial_policy", "initial_feedback", "candidates_per_round",
        "development", "confirmation", "inputs",
    }
    if type(config) is not dict or set(config) != fields or config["schema"] != CAMPAIGN_SCHEMA:
        raise ValueError("invalid outer campaign schema")
    if validate_policy(config["initial_policy"]) != config["initial_policy"]:
        raise ValueError("initial policy must be normalized")
    if type(config["initial_feedback"]) is not dict:
        raise ValueError("initial_feedback must be an object")
    if type(config["candidates_per_round"]) is not int or not 1 <= config["candidates_per_round"] <= 8:
        raise ValueError("candidates_per_round must be in 1..8")
    windows = config["confirmation"]
    if windows is not None and (type(windows) is not list or not windows):
        raise ValueError("confirmation must provide fresh evaluator windows")
    seen_cases = set()
    for spec in (config["development"], *(windows or [])):
        if type(spec) is not dict or set(spec) != {"suite", "command", "timeout_seconds"}:
            raise ValueError("invalid evaluator binding")
        argv = spec["command"]
        if type(argv) is not list or not argv or any(type(a) is not str or not a for a in argv):
            raise ValueError("evaluator command must be a nonempty argument array")
        seconds = spec["timeout_seconds"]
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("evaluator requires a positive timeout")
        suite = spec["suite"]
        validate_suite(suite)
        cases = set(suite["case_ids"])
        if seen_cases.intersection(cases):
            raise ValueError("development and confirmation windows must have disjoint case IDs")
        seen_cases.update(cases)
    _verify_inputs(config["inputs"])


def _verify_inputs(inputs):
    if type(inputs) is not list or not inputs:
        raise ValueError("campaign requires pinned input files")
    names = set()
    for ref in inputs:
        if (
            type(ref) is not dict or set(ref) != {"path", "sha256"}
            or type(ref["path"]) is not str or ref["path"] in names
        ):
            raise ValueError("invalid or duplicate pinned input")
        names.add(ref["path"])
        if hashlib.sha256(Path(ref["path"]).read_bytes()).hexdigest() != ref["sha256"]:
            raise ValueError(f"input digest differs: {ref['path']}")


@contextmanager
def _exclusive(state):
    with state.with_name(state.name + ".lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("another optimizer owns this campaign") from error
        yield


class OuterSearch:
    """A single writer with durable trial commitments before evaluator launch."""

    def __init__(self, db, config, *, read_only=False):
        self.db = db
        self.config = config
        if read_only:
            return
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS outer_config (
                id INTEGER PRIMARY KEY CHECK (id = 1), value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS outer_rounds (
                number INTEGER PRIMARY KEY, plan TEXT NOT NULL, report TEXT
            );
            CREATE TABLE IF NOT EXISTS outer_trials (
                request_sha256 TEXT PRIMARY KEY, round_number INTEGER NOT NULL,
                stage TEXT NOT NULL, request TEXT NOT NULL, outcome TEXT
            );
            CREATE TABLE IF NOT EXISTS outer_run_ids (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS outer_dispositions (
                request_sha256 TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
            );
        """)
        with db:
            db.execute("INSERT OR IGNORE INTO outer_config VALUES (1, ?)", (canonical(config),))
            if db.execute("SELECT value FROM outer_config WHERE id = 1").fetchone()[0] != canonical(config):
                raise ValueError("campaign differs from the ledger's frozen configuration")

    def reports(self):
        return [
            parse_json(row[0]) for row in self.db.execute(
                "SELECT report FROM outer_rounds WHERE report IS NOT NULL ORDER BY number"
            )
        ]

    def status(self):
        reports = self.reports()
        pending = self.db.execute(
            "SELECT plan FROM outer_rounds WHERE report IS NULL ORDER BY number LIMIT 1"
        ).fetchone()
        interrupted = [
            {"request_sha256": sha, "round": number, "stage": stage}
            for sha, number, stage in self.db.execute(
                "SELECT request_sha256, round_number, stage FROM outer_trials WHERE outcome IS NULL"
            )
        ]
        return {
            "campaign_sha256": digest(self.config),
            "mode": "confirmation_required" if self.config["confirmation"] else "development_only",
            "incumbent": reports[-1]["incumbent_after"] if reports
            else policy_ref(self.config["initial_policy"]),
            "rounds": reports,
            "evaluated_round_count": sum(report["status"] == "closed" for report in reports),
            "pending": parse_json(pending[0]) if pending else None,
            "open_trials": interrupted,
        }

    def plan(self, status):
        if status["pending"] is not None:
            return status["pending"]
        prior = status["rounds"]
        parent = status["incumbent"]
        tried = {c["sha256"] for report in prior for c in report["candidates"]}
        tried.add(parent["sha256"])
        evidence = {
            **(prior[-1]["next_feedback"] if prior else self.config["initial_feedback"]),
            "history": [
                {
                    "changes": candidate["changes"],
                    "decision": candidate["development"]["verdict"]["decision"],
                    "reason": candidate["development"]["verdict"]["reason"],
                    "metrics": {
                        "paired": {"regression": {
                            "losses": candidate["development"]["verdict"]["metrics"]["paired"]["regression"]["losses"]
                        }}
                    },
                }
                for report in prior for candidate in report["candidates"]
                if candidate.get("development") and candidate["development"]["verdict"]["metrics"] is not None
            ],
        }
        proposals = propose(parent["policy"], evidence, tried, limit=self.config["candidates_per_round"])
        if not proposals:
            return None
        if len(proposals) > self.config["candidates_per_round"]:
            raise ValueError("proposer exceeded the candidate budget")
        candidates = []
        for proposal in proposals:
            if type(proposal) is not dict or set(proposal) != {"policy", "changes", "reason", "prediction"}:
                raise ValueError("invalid proposed policy binding")
            child = policy_ref(validate_policy(proposal["policy"]))
            if child["sha256"] in tried:
                raise ValueError("proposer repeated an evaluated policy")
            if not all(type(proposal[k]) is str and proposal[k].strip() for k in ("reason", "prediction")):
                raise ValueError("proposal requires a reason and prediction")
            changes = [
                {"field": key, "from": parent["policy"][key], "to": value}
                for key, value in sorted(child["policy"].items()) if parent["policy"][key] != value
            ]
            tried.add(child["sha256"])
            candidates.append({
                **child, "changes": changes, "reason": proposal["reason"],
                "prediction": proposal["prediction"],
            })
        plan = {
            "round": len(prior) + 1, "incumbent": parent, "evidence": evidence, "candidates": candidates,
        }
        with self.db:
            self.db.execute("INSERT INTO outer_rounds VALUES (?, ?, NULL)", (plan["round"], canonical(plan)))
        return plan

    def trial(self, plan, candidate, stage, spec):
        suite = spec["suite"]
        request = {
            "schema": REQUEST_SCHEMA, "round": plan["round"], "stage": stage,
            "campaign_sha256": digest(self.config), "suite_sha256": digest(suite),
            "case_ids": suite["case_ids"], "setup": suite["setup"],
            "incumbent": plan["incumbent"], "candidate": policy_ref(candidate["policy"]),
            "change": candidate["changes"], "hypothesis": candidate["prediction"],
        }
        request_sha = digest(request)
        old = self.db.execute(
            "SELECT outcome FROM outer_trials WHERE request_sha256 = ?", (request_sha,)
        ).fetchone()
        if old is not None:
            if old[0] is None:
                raise ValueError(f"unreconciled evaluator launch for {request_sha}")
            return parse_json(old[0])
        _verify_inputs(self.config["inputs"])
        with self.db:
            self.db.execute("INSERT INTO outer_trials VALUES (?, ?, ?, ?, NULL)",
                            (request_sha, plan["round"], stage, canonical(request)))
        outcome, ids = _run_evaluator(spec, request, request_sha)
        try:
            _verify_inputs(self.config["inputs"])
        except (ValueError, OSError):
            outcome = _inconclusive(request_sha, "campaign_inputs_changed_after_evaluation")
            ids = []
        try:
            with self.db:
                self.db.executemany("INSERT INTO outer_run_ids VALUES (?)", [(id_,) for id_ in ids])
                self._close_trial(request_sha, outcome)
        except sqlite3.IntegrityError:
            outcome = _inconclusive(request_sha, "duplicate_measured_run")
            with self.db:
                self._close_trial(request_sha, outcome)
        return outcome

    def _close_trial(self, request_sha, outcome):
        self.db.execute("UPDATE outer_trials SET outcome = ? WHERE request_sha256 = ?",
                        (canonical(outcome), request_sha))

    def reconcile(self, document):
        """Import terminal evaluator evidence for this exact recorded request."""
        results = document.get("results", document) if type(document) is dict else {}
        if type(results) is not dict or type(results.get("request_sha256")) is not str:
            raise ValueError("terminal result must bind a recorded request")
        sha = results["request_sha256"]
        row = self.db.execute(
            """SELECT trial.request, trial.outcome FROM outer_trials AS trial
                 JOIN outer_rounds AS round ON round.number = trial.round_number
                WHERE trial.request_sha256 = ? AND round.report IS NULL""", (sha,)
        ).fetchone()
        if row is None:
            raise ValueError("no matching evaluator launch")
        outcome, ids = _verified_outcome(document, parse_json(row[0]), sha)
        if outcome["verdict"]["decision"] == "inconclusive":
            raise ValueError("reconciliation must provide complete case results")
        if row[1] is not None:
            previous = parse_json(row[1])
            if previous == outcome:
                return previous
            if previous["results"] is not None or previous["verdict"]["reason"] == "campaign_inputs_changed_after_evaluation":
                raise ValueError("evaluator already has a different recorded result")
        with self.db:
            if row[1] is not None:
                self._record_disposition(sha, "reconciled", parse_json(row[1]))
            try:
                self.db.executemany("INSERT INTO outer_run_ids VALUES (?)", [(id_,) for id_ in ids])
            except sqlite3.IntegrityError as error:
                raise ValueError("a measured run has already been recorded") from error
            self._close_trial(sha, outcome)
        return outcome

    def abandon(self, request_sha, reason):
        """Close an incomplete round after a terminal evaluator failure."""
        if type(reason) is not str or not reason.strip():
            raise ValueError("abandon requires a disposition reason")
        status = self.status()
        plan = status["pending"]
        if not plan:
            raise ValueError("no pending round")
        rows = self.db.execute(
            "SELECT request_sha256, stage, request, outcome FROM outer_trials WHERE round_number = ?",
            (plan["round"],),
        ).fetchall()
        trials = {sha: parse_json(outcome) for sha, _, _, outcome in rows if outcome is not None}
        stopped = trials.get(request_sha)
        if (
            len(trials) != len(rows) or stopped is None
            or stopped["verdict"]["decision"] != "inconclusive"
        ):
            raise ValueError("pending round lacks that terminal inconclusive evaluator outcome")
        development = {
            parse_json(request)["candidate"]["sha256"]: trials[sha]
            for sha, stage, request, _ in rows if stage == "development"
        }
        report = {
            "round": plan["round"], "status": "inconclusive", "decision": "retained",
            "incumbent_before": plan["incumbent"], "incumbent_after": plan["incumbent"],
            "reason": reason, "stopped_request_sha256": request_sha, "challenger": None,
            "candidates": [
                {**candidate, "development": development.get(candidate["sha256"])}
                for candidate in plan["candidates"]
            ],
            "confirmation": next((trials[sha] for sha, stage, _, _ in rows if stage == "confirmation"), None),
            "next_feedback": {k: v for k, v in plan["evidence"].items() if k != "history"},
        }
        with self.db:
            self._record_disposition(request_sha, "abandoned", {"reason": reason})
            self.db.execute("UPDATE outer_rounds SET report = ? WHERE number = ?",
                            (canonical(report), plan["round"]))
        return report

    def _record_disposition(self, request_sha, action, detail):
        self.db.execute("INSERT INTO outer_dispositions (request_sha256, action, detail) VALUES (?, ?, ?)",
                        (request_sha, action, canonical(detail)))

    def round(self, plan):
        candidates = []
        for child in plan["candidates"]:
            trial = self.trial(plan, child, "development", self.config["development"])
            candidates.append({**child, "development": trial})
            if trial["verdict"]["decision"] == "inconclusive":
                return {"round": plan["round"], "status": "inconclusive", "request": trial["request_sha256"]}
        development_setup = self.config["development"]["suite"]["setup"]
        unmeasured = set(development_setup.get("unmeasured_policy_fields", []))
        eligible = [c for c in candidates if c["development"]["verdict"]["decision"] == "promoted"]
        challenger = None
        confirmation = None
        adopted = None
        reason = "no_development_candidate_improved"
        if self.config["confirmation"]:
            used = self.db.execute(
                "SELECT COUNT(*) FROM outer_trials WHERE stage = 'confirmation' AND round_number < ?",
                (plan["round"],),
            ).fetchone()[0]
            windows = self.config["confirmation"]
            if used < len(windows):
                window = windows[used]
                setup = window["suite"]["setup"]
                unsupported = set(setup.get("unsupported_policy_fields", []))
                compatible = [c for c in eligible if not _fields(c) & unsupported]
                challenger = max(compatible, key=_rank, default=None)
                if challenger is None:
                    probe = unmeasured & set(setup.get("probe_policy_fields", []))
                    challengers = [
                        c for c in candidates if _fields(c) & probe and not _fields(c) & unsupported
                        and _no_proxy_loss(c)
                    ]
                    challenger = min(challengers, key=lambda c: len(c["changes"]), default=None)
                if challenger:
                    confirmation = self.trial(plan, challenger, "confirmation", window)
                    reason = confirmation["verdict"]["reason"]
                    if confirmation["verdict"]["decision"] == "inconclusive":
                        return {"round": plan["round"], "status": "inconclusive",
                                "request": confirmation["request_sha256"]}
                    if confirmation["verdict"]["decision"] == "promoted":
                        adopted = challenger
                elif eligible:
                    reason = "no_confirmation_evaluator_for_changed_fields"
            elif eligible:
                reason = "confirmation_windows_exhausted"
        else:
            challenger = max((c for c in eligible if not _fields(c) & unmeasured), key=_rank, default=None)
            if challenger:
                adopted = challenger
                reason = challenger["development"]["verdict"]["reason"]
            elif eligible:
                reason = "development_cannot_measure_changed_fields"

        next_feedback = plan["evidence"]
        arm = "candidate" if adopted else "incumbent"
        trial = adopted["development"] if adopted else candidates[0]["development"]
        next_feedback = {k: v for k, v in next_feedback.items() if k != "history"}
        next_feedback.update(trial["feedback"].get(arm, {}))
        report = {
            "round": plan["round"], "status": "closed", "incumbent_before": plan["incumbent"],
            "incumbent_after": policy_ref(adopted["policy"]) if adopted else plan["incumbent"],
            "decision": "promoted" if adopted else "retained", "reason": reason,
            "candidates": candidates, "challenger": challenger["sha256"] if challenger else None,
            "confirmation": confirmation, "next_feedback": next_feedback,
        }
        with self.db:
            self.db.execute("UPDATE outer_rounds SET report = ? WHERE number = ?",
                            (canonical(report), plan["round"]))
        return report


def _rank(candidate):
    metrics = candidate["development"]["verdict"]["metrics"]
    tokens = metrics["candidate"]["tokens"]["total"]
    return (
        metrics["paired"]["target"]["net_gain"], metrics["paired"]["regression"]["net_gain"],
        -tokens if tokens is not None else -math.inf, -len(candidate["changes"]),
    )


def _fields(candidate):
    return {change["field"] for change in candidate["changes"]}


def _no_proxy_loss(candidate):
    measurements = candidate["development"]["verdict"]["metrics"]["paired"]
    return all(not measurements[field]["losses"] for field in ("target", "regression"))


def _inconclusive(sha, reason):
    return {
        "request_sha256": sha, "verdict": {"decision": "inconclusive", "reason": reason, "metrics": None},
        "results": None, "feedback": {},
    }


def _termination_interrupt(_signum, _frame):
    raise KeyboardInterrupt


@contextmanager
def _observe_termination():
    """Let the CLI reap its evaluator on SIGTERM as on a keyboard interrupt."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGTERM, _termination_interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _reap_evaluator(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()


def _run_evaluator(spec, request, request_sha):
    envelope = {"status": "ready", "request": request, "request_sha256": request_sha}
    try:
        with subprocess.Popen(
            spec["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True,
        ) as process:
            try:
                with _observe_termination():
                    raw, _ = process.communicate(
                        canonical(envelope).encode("utf-8") + b"\n", timeout=spec["timeout_seconds"],
                    )
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
                _reap_evaluator(process)
                reason = "evaluator_timeout" if isinstance(error, subprocess.TimeoutExpired) else "evaluator_interrupted"
                return _inconclusive(request_sha, reason), []
        if process.returncode != 0:
            return _inconclusive(request_sha, f"evaluator_exit_{process.returncode}"), []
    except OSError:
        return _inconclusive(request_sha, "evaluator_start_failed"), []
    try:
        return _verified_outcome(parse_json(raw), request, request_sha)
    except (ValueError, RecursionError):
        return _inconclusive(request_sha, "invalid_evaluation_evidence"), []


def _verified_outcome(document, request, request_sha):
    feedback = {}
    results = document
    if type(document) is dict and set(document) == {"results", "feedback"}:
        results, feedback = document["results"], document["feedback"]
        if type(feedback) is not dict or any(
            arm not in ("incumbent", "candidate") or type(fields) is not dict
            for arm, fields in feedback.items()
        ):
            raise ValueError("invalid evaluator feedback")
    verdict = evaluate_results(request, request_sha, results)
    ids = [row[arm]["run_id"] for row in results["rows"] for arm in ("incumbent", "candidate")]
    return {
        "request_sha256": request_sha, "verdict": verdict, "results": results, "feedback": feedback,
    }, ids


def evolve(state: Path, config, rounds: int):
    """Run up to the requested total number of closed rounds in this campaign."""
    if type(rounds) is not int or rounds < 1:
        raise ValueError("rounds must be a positive integer total")
    validate_campaign(config)
    with _exclusive(state), closing(sqlite3.connect(state)) as db:
        search = OuterSearch(db, config)
        completed = sum(report["status"] == "closed" for report in search.reports())
        for _ in range(completed, rounds):
            plan = search.plan(search.status())
            if plan is None:
                return {**search.status(), "status": "exhausted"}
            report = search.round(plan)
            if report["status"] == "inconclusive":
                return {**search.status(), "status": "inconclusive", "stopped_trial": report}
        return {**search.status(), "status": "round_budget_reached"}


def outer_status(state: Path):
    with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT value FROM outer_config WHERE id = 1").fetchone()
        if row is None:
            raise ValueError("outer campaign configuration not found")
        return OuterSearch(db, parse_json(row[0]), read_only=True).status()


def resolve_pending(state: Path, *, results=None, request_sha=None, reason=None):
    """Reconcile an evaluator response or record why a terminal failure was left unresolved."""
    if not state.is_file():
        raise ValueError("campaign ledger not found")
    with _exclusive(state), closing(sqlite3.connect(state)) as db:
        row = db.execute("SELECT value FROM outer_config WHERE id = 1").fetchone()
        if row is None:
            raise ValueError("outer campaign configuration not found")
        config = parse_json(row[0])
        search = OuterSearch(db, config)
        if results is not None:
            _verify_inputs(config["inputs"])
            return search.reconcile(results)
        return search.abandon(request_sha, reason)


def active_policy(state: Path):
    """Return the policy a caller can apply after a confirmation-required campaign."""
    status = outer_status(state)
    if status["mode"] != "confirmation_required":
        raise ValueError("development-only results cannot supply an active policy")
    return status["incumbent"]
