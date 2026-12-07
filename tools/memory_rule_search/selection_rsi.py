"""Carry a frozen Codex card-selection comparison through successive RSI rounds."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from .loop import canonical, parse_json
from .native_eval import _sha
from .repo_eval import ROOT
from .repo_pair_absence import audit
from .repo_pair_results import render, summarize


SCHEMA = "memory-rule-search.codex-selection-campaign/v1"
ARTIFACT_ROOT = ROOT / "artifacts/memory-rule-search"
PINNED_SOURCES = (
    "selection_rsi.py", "selection_trial.py", "selection_rules.py", "repo_pair.py",
    "repo_pair_absence.py", "repo_pair_results.py", "repo_pair_proposal.py", "policy.py", "proposer.py", "loop.py",
    "native_eval.py", "repo_eval.py", "repo_matrix.py", "repo_matrix_history.py",
)
ROUND_NAME = re.compile(r"round-(\d{3,})\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")
TERMINAL_EVENTS = {
    "round_limit_reached", "candidate_space_exhausted", "stopped_credit_exhausted",
    "stopped_unscored_evidence", "stopped_execution_exception", "stopped_closure_unverified",
}


def _path(path):
    path = Path(path).absolute()
    if (not path.is_relative_to(ARTIFACT_ROOT) or path == ARTIFACT_ROOT or ".." in path.parts
            or any(part.is_symlink() for part in (path, *path.parents))):
        raise ValueError("ordinary campaign path under the memory-rule artifacts is required")
    return path


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write(path, value):
    """Record one immutable journal entry and return its bytes' commitment."""
    path = _path(path)
    raw = (canonical(value) + "\n").encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}-") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
        os.link(stream.name, path)
    _sync_directory(path.parent)
    return _sha(raw)


def _read(path, expected=None):
    path = _path(path)
    if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("ordinary, bounded campaign journal entry required")
    raw = path.read_bytes()
    digest = _sha(raw)
    if expected is not None and digest != expected:
        raise ValueError("campaign artifact differs from its recorded commitment")
    value = parse_json(raw)
    if not isinstance(value, dict):
        raise ValueError("campaign journal entry must be an object")
    return value, digest


def _source_pins():
    return {name: _sha(Path(__file__).with_name(name).read_bytes()) for name in PINNED_SOURCES}


def _manifest(context, rounds):
    return {
        "schema": SCHEMA, "max_rounds": rounds, "provider": "codex",
        "initial_rule": context.initial_rule,
        "source_pins": _source_pins(),
        "selection": "different historical top-one card",
        "decision": "repaired target test using verified paired delivery",
        "regression": "observation_only", "stop_on_credit": True,
    }


@contextmanager
def _locked(root):
    root.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(_path(root / ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("another process owns this campaign") from exc
        yield
    finally:
        os.close(descriptor)


def _slot(root, number):
    return _path(root / f"round-{number:03d}")


def _validate_round(plan, number, incumbent, seen):
    contrast = plan.get("exposure_contrast_sha256")
    if (plan.get("round_number") != number or plan.get("incumbent_rule") != incumbent
            or type(contrast) is not str or not HASH.fullmatch(contrast) or contrast in seen
            or not isinstance(plan.get("candidate_rule"), dict) or plan["candidate_rule"] == incumbent):
        raise ValueError("wrong or previously attempted campaign contrast")
    return contrast


def _launch_entry(campaign_sha, previous_sha, number, plan_sha, parent):
    return {"schema": SCHEMA, "campaign_sha256": campaign_sha, "prior_close_sha256": previous_sha,
            "round_number": number, "plan_sha256": plan_sha, "controller_pid": parent}


def _verify_close(folder, close, plan, plan_sha, launch_sha):
    if (close.get("schema") != SCHEMA or close.get("plan_sha256") != plan_sha
            or close.get("launch_sha256") != launch_sha):
        raise ValueError("round close differs from the frozen launch")
    native, _ = _read(folder / "native/receipt.json", close["native_receipt_sha256"])
    observed, _ = _read(folder / "exit.json", close["exit_sha256"])
    if (observed.get("launch_sha256") != launch_sha or type(observed.get("returncode")) is not int
            or native.get("plan_sha256") != plan_sha or native.get("provider") != "codex"):
        raise ValueError("round exit or native receipt differs from the frozen launch")
    closure_sha = close["owned_absence_sha256"]
    closure = _read(folder / "owned-absence.json", closure_sha)[0] if closure_sha is not None else None
    if closure is not None and (closure.get("plan_sha256") != plan_sha
            or closure.get("native_receipt_sha256") != close["native_receipt_sha256"]
            or closure.get("controller_os_exit") != observed["returncode"]
            or closure.get("native_status") != native["status"]):
        raise ValueError("owned-absence observation differs from the native exit")
    for filename, expected in close["report_sha256s"].items():
        if filename not in ("report.zh.md", "results.csv"):
            raise ValueError("unexpected campaign report artifact")
        if _sha(_path(folder / "report" / filename).read_bytes()) != expected:
            raise ValueError("a closed round's report has changed")
    credit = _observed_credit(plan, folder / "native", native)
    status = _closure_status(native, closure, credit)
    decision = native["summary"]["decision"] if status == "completed" else "inconclusive"
    chosen = plan["candidate_rule"] if decision == "promote" else plan["incumbent_rule"]
    if (close.get("status") != status or close.get("decision") != decision or close.get("next_rule") != chosen
            or close.get("counts") != native["summary"]["counts"]):
        raise ValueError("round close differs from the observed decision")


def _state(root, manifest, campaign_sha):
    incumbent = manifest["initial_rule"]
    seen, rounds, previous_sha, pending = set(), [], None, None
    numbers = []
    for path in root.iterdir():
        if match := ROUND_NAME.fullmatch(path.name):
            number = int(match[1])
            if path != _slot(root, number):
                raise ValueError("campaign slot has a noncanonical name")
            numbers.append(number)
    if sorted(numbers) != list(range(1, len(numbers) + 1)) or len(numbers) > manifest["max_rounds"]:
        raise ValueError("campaign slots must be contiguous and within the round limit")
    for number in range(1, len(numbers) + 1):
        if rounds and rounds[-1]["status"] != "completed":
            raise ValueError("a later round followed a terminal stop")
        folder = _slot(root, number)
        if not (folder / "plan.json").is_file():
            pending = {"round": number, "status": "plan_uncommitted"}
            break
        plan, plan_sha = _read(folder / "plan.json")
        contrast = _validate_round(plan, number, incumbent, seen)
        if not (folder / "launch.json").is_file():
            pending = {"round": number, "status": "launch_uncommitted"}
            break
        launch, launch_sha = _read(folder / "launch.json")
        pid = launch.get("controller_pid")
        if type(pid) is not int or pid <= 0 or launch != _launch_entry(
                campaign_sha, previous_sha, number, plan_sha, pid):
            raise ValueError("round launch differs from the campaign chain")
        if not (folder / "close.json").is_file():
            pending = {"round": number, "status": "registered_round_unclosed", "controller_pid": pid}
            if (folder / "exit.json").is_file() and _observed_credit(plan, folder / "native", {}):
                pending["status"] = "stopped_credit_exhausted"
            break
        close, previous_sha = _read(folder / "close.json")
        _verify_close(folder, close, plan, plan_sha, launch_sha)
        rounds.append({"round": number, "status": close["status"], "decision": close["decision"],
                       "changes": plan["proposal"]["changes"], "counts": close["counts"],
                       "report": str(folder / "report/report.zh.md") if close["report_sha256s"] else None})
        incumbent = close["next_rule"]
        seen.add(contrast)
    if pending is not None and pending["round"] != len(numbers):
        raise ValueError("a later round followed an unclosed launch")
    return incumbent, seen, rounds, previous_sha, pending


def _observed_credit(plan, root, receipt):
    if receipt.get("status") == "stopped_credit_exhausted":
        return True
    for case in plan["cases"]:
        for arm in case["arm_order"]:
            for role in ("implementation", "review"):
                path = _path(root / case["repo_id"] / arm / f"{role}.json")
                if path.is_file():
                    terminal, _ = _read(path)
                    if terminal.get("stop_cause") == "provider_credit_exhausted" or (
                            terminal.get("credit_observation") == "confirmed"
                            and terminal.get("credit_terminal_error_count", 0) > 0):
                        return True
    return False


def _closure_status(receipt, closure, credit):
    if credit:
        return "stopped_credit_exhausted"
    if closure is None or closure.get("closure_status") != "observed":
        return "stopped_closure_unverified"
    return receipt["status"]


def _emit(value):
    print(canonical(value), flush=True)


def _execute(context, folder, manifest, plan, plan_sha, launch_sha):
    destination = folder / "native"
    result = subprocess.run(
        [sys.executable, "-B", "-m", "tools.memory_rule_search.selection_trial", "run",
         "--plan", str(folder / "plan.json"), "--plan-sha256", plan_sha, "--output", str(destination)],
        cwd=ROOT, check=False,
    )
    exit_sha = _write(folder / "exit.json", {"launch_sha256": launch_sha, "returncode": result.returncode})
    if not (destination / "receipt.json").is_file():
        credit = _observed_credit(plan, destination, {})
        _emit({"event": "stop", "round": plan["round_number"], "status": (
            "stopped_credit_exhausted" if credit else "registered_round_unclosed")})
        return None
    receipt, receipt_sha = _read(destination / "receipt.json")
    if receipt.get("plan_sha256") != plan_sha or receipt.get("provider") != "codex":
        raise ValueError("native receipt does not commit to this Codex round")
    credit = _observed_credit(plan, destination, receipt)
    if credit:
        _emit({"event": "credit_stop", "round": plan["round_number"]})
    if manifest["source_pins"] != _source_pins():
        raise ValueError("campaign source changed during the round")
    summary = summarize(plan["cases"], {key: base["checks"] for key, base in context.bases.items()},
                        receipt["results"], status=receipt["status"])
    if summary != receipt["summary"]:
        raise ValueError("controller and native target decisions disagree")
    closure = audit(folder / "plan.json", plan_sha, destination / "receipt.json", receipt_sha, result.returncode)
    closure_sha = _write(folder / "owned-absence.json", closure)
    status = _closure_status(receipt, closure, credit)
    decision = summary["decision"] if status == "completed" else "inconclusive"
    next_rule = plan["candidate_rule"] if decision == "promote" else plan["incumbent_rule"]
    report_folder = _path(folder / "report")
    report_folder.mkdir()
    report_receipt = {**receipt, "summary": {**summary, "decision": decision}}
    if status != "completed":
        report_receipt["summary"]["status"] = status
    files = render(report_folder, plan, report_receipt)
    report_digests = {path.name: _sha(_path(path).read_bytes()) for path in files.values()}
    close = {"schema": SCHEMA, "plan_sha256": plan_sha, "launch_sha256": launch_sha,
             "exit_sha256": exit_sha, "native_receipt_sha256": receipt_sha,
             "owned_absence_sha256": closure_sha, "report_sha256s": report_digests,
             "status": status, "decision": decision, "next_rule": next_rule, "counts": summary["counts"]}
    return close, _write(folder / "close.json", close)


def _terminal(root, campaign_sha, previous_sha, status, diagnostics=None):
    if status not in TERMINAL_EVENTS:
        raise ValueError("invalid terminal campaign status")
    entry = {"schema": SCHEMA, "campaign_sha256": campaign_sha, "last_close_sha256": previous_sha,
             "status": status, "diagnostics": diagnostics}
    _write(root / "terminal.json", entry)
    _emit({"event": "campaign_closed", "status": status, "campaign": str(root), "diagnostics": diagnostics})


def status(root):
    manifest, campaign_sha = _read(root / "campaign.json")
    if manifest.get("schema") != SCHEMA or type(manifest.get("max_rounds")) is not int or manifest["max_rounds"] <= 0:
        raise ValueError("invalid frozen selection campaign")
    incumbent, _, rounds, previous, pending = _state(root, manifest, campaign_sha)
    final = None
    if (root / "terminal.json").is_file():
        final, _ = _read(root / "terminal.json")
        if (final.get("schema") != SCHEMA or final.get("campaign_sha256") != campaign_sha
                or final.get("last_close_sha256") != previous or final.get("status") not in TERMINAL_EVENTS):
            raise ValueError("terminal campaign record differs from the closed chain")
    current = pending["status"] if pending else rounds[-1]["status"] if rounds and rounds[-1]["status"] != "completed" else "ready"
    return {"status": final["status"] if final else current, "max_rounds": manifest["max_rounds"],
            "completed_rounds": sum(row["status"] == "completed" for row in rounds), "rounds": rounds,
            "incumbent_rule": incumbent, "pending": pending, "diagnostics": final["diagnostics"] if final else None}


def run(root, rounds, context):
    from .selection_trial import propose_round

    with _locked(root):
        manifest = _manifest(context, rounds)
        record = root / "campaign.json"
        if record.is_file():
            frozen, campaign_sha = _read(record)
            if frozen != manifest:
                raise ValueError("configuration differs from the frozen selection campaign")
        else:
            if any(path.name != ".lock" for path in root.iterdir()):
                raise ValueError("new campaign output is not empty")
            campaign_sha = _write(record, manifest)
        if (root / "terminal.json").is_file():
            observed = status(root)
            _emit(observed)
            return observed["status"]
        incumbent, seen, history, previous, pending = _state(root, manifest, campaign_sha)
        if pending is not None:
            _emit({"event": "stop", **pending})
            return pending["status"]
        if history and history[-1]["status"] != "completed":
            _terminal(root, campaign_sha, previous, history[-1]["status"])
            return history[-1]["status"]
        for number in range(len(history) + 1, rounds + 1):
            if _source_pins() != manifest["source_pins"]:
                raise ValueError("campaign source changed before a trial")
            proposal = propose_round(context, incumbent, seen, number)
            if proposal is None:
                _terminal(root, campaign_sha, previous, "candidate_space_exhausted", context.last_diagnostics)
                return "candidate_space_exhausted"
            plan, _ = proposal
            contrast = _validate_round(plan, number, incumbent, seen)
            folder = _slot(root, number)
            folder.mkdir()
            _sync_directory(root)
            plan_sha = _write(folder / "plan.json", plan)
            launch = _launch_entry(campaign_sha, previous, number, plan_sha, os.getpid())
            launch_sha = _write(folder / "launch.json", launch)
            _emit({"event": "round_started", "round": number, "changes": plan["proposal"]["changes"],
                   "why": plan["proposal"].get("why"), "plan_sha256": plan_sha})
            observed = _execute(context, folder, manifest, plan, plan_sha, launch_sha)
            if observed is None:
                return status(root)["status"]
            close, previous = observed
            _emit({"event": "round_closed", "round": number, "status": close["status"],
                   "decision": close["decision"], "counts": close["counts"],
                   "report": str(folder / "report/report.zh.md")})
            if close["status"] != "completed":
                _terminal(root, campaign_sha, previous, close["status"])
                return close["status"]
            incumbent = close["next_rule"]
            seen.add(contrast)
        _terminal(root, campaign_sha, previous, "round_limit_reached")
        return "round_limit_reached"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preview", "run", "status"))
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.rounds <= 0:
        parser.error("--rounds must be positive")
    root = _path(args.output)
    if args.action == "status":
        _emit(status(root))
        return 0
    from .selection_trial import propose_round, scope

    context = scope()
    if args.action == "run":
        return int(run(root, args.rounds, context) not in {"round_limit_reached", "candidate_space_exhausted"})
    else:
        seen, number, incumbent = set(), 1, context.initial_rule
        if (root / "campaign.json").is_file():
            manifest, campaign_sha = _read(root / "campaign.json")
            if manifest != _manifest(context, args.rounds):
                raise ValueError("configuration differs from the frozen selection campaign")
            incumbent, seen, history, _, pending = _state(root, manifest, campaign_sha)
            number = len(history) + 1
            if pending or number > args.rounds or (root / "terminal.json").is_file() or (
                    history and history[-1]["status"] != "completed"):
                _emit(status(root))
                return 0
        proposal = propose_round(context, incumbent, seen, number)
        _emit({"provider_called": False, "max_rounds": args.rounds, "round": number,
               "proposal": proposal[0]["proposal"] if proposal is not None else None,
               "diagnostics": context.last_diagnostics})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
