"""Start a fresh Codex memory sequence for each of the nine registered repos."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import os
from pathlib import Path
import re
import signal
import tempfile
import time

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    render_lessons_prompt, write_transferable_memory_card,
)
from tools.memory_rule_search import repo_matrix, repo_matrix_history, repo_pair, repo_pair_absence, selection_trial
from tools.memory_rule_search.capture_admission import SourceCaptureEvidence, admit_capture
from tools.memory_rule_search.loop import canonical, digest
from tools.memory_rule_search.native_eval import _ACTIVE_PROCESSES, _interrupted, _kill_owned, _sha, _write
from tools.memory_rule_search.policy import Selection
from tools.memory_rule_search.repo_eval import ROOT, REVIEW_RESERVE_SECONDS, SOLVER_SECONDS, TEST_SECONDS, _case, _codec
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS

from .ranking import RecallPolicy, recall_ranked
from .retrieval import Evidence, TaskContext, retrieve
from .v2 import from_card

SCHEMA = "personal-memory/nine-repository-online-sequence/v1"
DIAGNOSIS = ROOT / "artifacts/memory-rule-search/personal-memory-diagnostic-rsi-20261124-001/report.json"
POLICY = RecallPolicy(prioritize_references=True)
CANDIDATE_LIMIT = 8
PACKET_POLICY = {**repo_matrix.POLICIES["max1"]}


def _pins():
    root = Path(__file__).parent
    local = ("nine_repo_sequence.py", "sequence_roles.py", "sequence_report.py", "ranking.py",
             "retrieval.py", "store.py", "v2.py")
    capture_admission = ROOT / "tools/memory_rule_search/capture_admission.py"
    v2_capture = ROOT / "src/agent_memory_lab/experiment_orchestrator/memory_probe_memory_v2.py"
    return {**repo_matrix._source_pins(), **repo_pair._source_pins(),
            **{name: _sha((root / name).read_bytes()) for name in local},
            "capture_admission.py": _sha(capture_admission.read_bytes()),
            "memory_probe_memory_v2.py": _sha(v2_capture.read_bytes())}


def _context(row, text):
    chunks, remaining = [], text.encode("utf-8")
    while remaining:
        chunk = remaining[:16_384].decode("utf-8", errors="ignore")
        chunks.append(chunk)
        remaining = remaining[len(chunk.encode("utf-8")):]
    return TaskContext(row["repo_id"], row["task_id"], row["repository_revision"], chunks[0], tuple(
        Evidence(f"public-issue-{index}", "documentation", row["task_id"], chunk)
        for index, chunk in enumerate(chunks[1:], 2) if chunk.strip()
    ))


def plan():
    from .sequence_roles import AUX_SECONDS

    repo_matrix.load_extension(repo_matrix.EXTENSION, repo_matrix.EXTENSION_SHA256)
    diagnosis_sha = _sha(DIAGNOSIS.read_bytes())
    trial = repo_pair._read_bound(DIAGNOSIS, diagnosis_sha)["diagnosis"]["reference_replay"]
    if trial["policy"] != asdict(POLICY):
        raise ValueError("reference challenger differs")
    snapshot = repo_matrix_history._Snapshot()
    cases = []
    for repo in repo_matrix.REPOSITORIES:
        source = snapshot.groups[(repo, "codex")]
        for historical in source:
            assignment = historical["assignment"]
            spec, text, metadata = _case(repo, assignment["task_id"])
            if (spec.scenario_id, metadata["position"]) != (assignment["scenario_id"], assignment["position"]):
                raise ValueError("public task order differs from sealed original order")
            if tuple(row["assignment"]["task_id"] for row in source) != spec.task_ids:
                raise ValueError("public inventory differs from sealed original scope")
            row = {**metadata, "repo_id": repo}
            _context(row, text)
            cases.append(row)
    return {"schema": SCHEMA, "provider": "codex", "model": MODEL_SETTINGS["codex"],
            "source_pins": _pins(), "diagnosis_sha256": diagnosis_sha, "recall_policy": asdict(POLICY),
            "repository_extension_sha256": repo_matrix.EXTENSION_SHA256,
            "solver_seconds": SOLVER_SECONDS, "evaluation_seconds": TEST_SECONDS,
            "applicability_seconds": AUX_SECONDS, "writeback_seconds": AUX_SECONDS,
            "candidate_limit": CANDIDATE_LIMIT, "delivery_limit": PACKET_POLICY["max_cards"],
            "memory_proxy_tokens_max": PACKET_POLICY["proxy_token_budget"],
            "starting_bank": "empty_per_repository", "old_card_import": False,
            "native_code_session": "fresh_per_task", "regression_comparison_weight": "observation_only",
            "writeback_evidence": "T_and_R_pass_with_valid_readonly_capture_and_owned_cleanup",
            "provider_credit_stop": True, "cases": cases}


def _card_metadata(card):
    return {"source_task_id": card.source_task_id, "source_revision": card.source_revision,
            "memory_id": card.memory_id, "card_sha256": card.content_sha256}


def _aux_stop(terminal):
    cause = terminal["stop_cause"]
    if cause == "provider_credit_exhausted":
        return "stopped_credit_exhausted"
    if not terminal["owned_process_group_absent"]:
        return "stopped_owned_process_unclosed"
    if terminal["completed"] or cause == "deadline":
        return None
    return "stopped_native_auxiliary"


def _select(row, text, bank, cwd, encode, result):
    from .sequence_roles import judge

    records = {from_card(card, row["repo_id"], "repository"): card for card in bank}
    by_id = {record.memory_id: card for record, card in records.items()}
    context = _context(row, text)
    request = recall_ranked(records, context, policy=POLICY, limit=CANDIDATE_LIMIT)
    result["ranked"] = [_card_metadata(by_id[item.record.memory_id]) for item in request.candidates]
    result["applicability_request_sha256"] = request.request_sha256
    if not request.candidates:
        result["selection_status"] = "empty_bank"
        return Selection((), ""), None
    batch, terminal = judge(request, cwd)
    result["applicability_role"] = terminal
    if stop := _aux_stop(terminal):
        return Selection((), ""), stop
    try:
        retrieved = retrieve(request, batch, limit=PACKET_POLICY["max_cards"])
    except ValueError:
        result["selection_status"] = "invalid_assessment"
        return Selection((), ""), None
    result["applicability"] = [{k: entry[k] for k in ("memory_id", "status")}
                               for entry in retrieved["audit"]]
    cards = tuple(by_id[entry["memory_id"]] for entry in retrieved["selected"])
    if not cards:
        result["selection_status"] = "no_admitted_card" if batch is not None else "assessment_unavailable"
        return Selection((), ""), None
    try:
        body = render_lessons_prompt(cards, text)
    except MemoryCardError:
        result["selection_status"] = "render_budget_exceeded"
        return Selection((), ""), None
    if len(encode(body)) > PACKET_POLICY["proxy_token_budget"]:
        result["selection_status"] = "render_budget_exceeded"
        return Selection((), ""), None
    result["selection_status"] = "selected"
    result["selected"] = [_card_metadata(card) for card in cards]
    return Selection(cards, body), None


def _evaluator_absence(checks):
    entries = checks["owned_evaluator_cleanup"]
    names = [entry["name"] for entry in entries]
    if len(names) != len(set(names)) or any(not repo_pair_absence.EVALUATOR.fullmatch(name) for name in names):
        raise ValueError("invalid exact evaluator identities")
    return repo_pair_absence._observe_docker(sorted(names))


def _capture(row, text, workspace, spec, directory, result):
    from .sequence_roles import capture

    raw, terminal = capture(text, workspace)
    result["capture_role"] = terminal
    if repo_matrix._tree(spec, workspace) != result["candidate_tree_sha256"]:
        return None, "stopped_candidate_integrity"
    if stop := _aux_stop(terminal):
        return None, stop
    checks = result["checks"]
    evidence = SourceCaptureEvidence(
        row["task_id"], result["run_id"], row["repository_revision"], "first_try_success",
        checks["target"], checks["regression"], cleanup_proven=True,
        candidate_unchanged=True, capture_completed=terminal["completed"],
        evidence_sha256=digest({k: result[k] for k in ("checks", "roles", "candidate_tree_sha256",
                                                      "capture_role", "evaluator_absence")}),
    )
    admission = admit_capture(raw, evidence)
    result["writeback"] = {**admission.metadata(), "source_task_id": row["task_id"]}
    if admission.card:
        write_transferable_memory_card(directory.resolve(), "memory-card.json", admission.card)
    return admission.card, None


def _solve(row, text, spec, workspace, directory, selection, result, observer, deadlines):
    result["base_tree_sha256"] = repo_matrix._checkout(spec, row["task_id"], workspace)
    result["exposure"] = repo_pair._packet_evidence(PACKET_POLICY, selection, text)
    _write(directory / "input.json", {"base_tree_sha256": result["base_tree_sha256"],
           "exposure": result["exposure"], "selected": result["selected"]})
    started = time.monotonic()
    for role in repo_pair.ROLES:
        seconds = SOLVER_SECONDS - (time.monotonic() - started)
        if seconds <= 0:
            break
        if role == "implementation":
            seconds = min(seconds, SOLVER_SECONDS - REVIEW_RESERVE_SECONDS)
        terminal = observer.run_role("codex", workspace, text, role, selection.body, seconds)
        result["roles"][role] = terminal
        _write(directory / f"{role}.json", terminal)
        expected = result["exposure"][role]
        if (terminal.get("stdin_sha256") != expected["stdin_sha256"]
                or terminal.get("memory_sha256") != expected["sha256"]
                or terminal.get("role") != role or terminal.get("model") != MODEL_SETTINGS["codex"]["model"]
                or terminal.get("effort") != MODEL_SETTINGS["codex"]["effort"]):
            return None, "stopped_delivery_evidence"
        result["delivered"][role] = terminal["stdin_submitted"] is True
        if terminal["stop_cause"] or not all(terminal[key] is True for key in (
                "completed", "stdin_submitted", "owned_process_group_absent")):
            break

    roles = list(result["roles"].values())
    closed = len(roles) == len(repo_pair.ROLES) and all(
        role["stop_cause"] is None and role["completed"] is True and role["stdin_submitted"] is True
        and role["owned_process_group_absent"] is True for role in roles)
    if not closed:
        status = selection_trial._unscored_status({"roles": roles, "checks": None,
                                                   "candidate_tree_sha256": None}, deadlines)
        result["solver_status"] = status
        return None, status if status != "budget_unknown" else None

    result["candidate_tree_sha256"] = repo_matrix._tree(spec, workspace)
    checks = repo_matrix._checks(spec, row, workspace, directory / "evaluation")
    result["checks"] = checks
    result["evaluator_absence"] = _evaluator_absence(checks)
    if (repo_matrix._tree(spec, workspace) != result["candidate_tree_sha256"]
            or result["evaluator_absence"]["status"] not in ("absent", "no_journaled_names")
            or checks["target"] is None or checks["provider_called"] is not False):
        return None, "stopped_evaluator_evidence"
    if not checks["lifecycle"] or not all(value is True for value in checks["lifecycle"].values()):
        return None, "stopped_evaluator_cleanup"
    if checks["target"] is True and checks["regression"] is True:
        return _capture(row, text, workspace, spec, directory, result)
    return None, None


def _directory(root, row):
    task = row["task_id"]
    if row["repo_id"] not in repo_matrix.REPOSITORIES or not re.fullmatch(r"[A-Za-z0-9_.-]+", task) or task in (".", ".."):
        raise ValueError("expected registered ordinary task identifier")
    return root / row["repo_id"] / f"{row['position']:02d}-{task}"


def _key(row):
    return {k: row[k] for k in ("repo_id", "task_id", "position")}


def run(frozen, plan_sha, output):
    if frozen["source_pins"] != _pins() or frozen["schema"] != SCHEMA:
        raise ValueError("source differs from plan")
    if _sha(DIAGNOSIS.read_bytes()) != frozen["diagnosis_sha256"]:
        raise ValueError("diagnosis differs from plan")
    repo_matrix.load_extension(repo_matrix.EXTENSION, repo_matrix.EXTENSION_SHA256)
    observer = repo_pair._helper("credit_role_v3.py")
    deadlines = repo_pair._helper("continue-003.py")
    encode = _codec()
    output = repo_pair._new_output(output)
    _write(output / "request.json", {"schema": SCHEMA, "plan_sha256": plan_sha,
                                    "provider": "codex", "pid": os.getpid()})
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _interrupted)
    rows, bank = [], []
    active, previous, error = None, None, None
    status = "completed"
    try:
        for row in frozen["cases"]:
            if _pins() != frozen["source_pins"]:
                raise ValueError("sequence sources changed")
            repo = row["repo_id"]
            if repo != previous:
                bank = []
                if row["position"] != 1:
                    raise ValueError("each repository must begin with position one")
                previous = repo
            spec, text, actual = _case(repo, row["task_id"])
            if row != {**actual, "repo_id": repo}:
                raise ValueError("registered task identity changed")
            directory = _directory(output, row)
            directory.mkdir(parents=True, exist_ok=False)
            active = _key(row)
            result = {**active, "run_id": f"online-{plan_sha[:12]}-{repo}-{row['position']}",
                      "bank_before": [_card_metadata(card) for card in bank], "ranked": [],
                      "selected": [], "roles": {}, "delivered": {}, "checks": None, "writeback": None}
            _write(directory / "request.json", {**active, "plan_sha256": plan_sha,
                   "task_sha256": row["task_sha256"], "bank_before": result["bank_before"]})
            print(canonical({**active, "status": "registered", "bank_before": len(bank)}), flush=True)
            with tempfile.TemporaryDirectory(prefix="personal-memory-online-") as temporary:
                root = Path(temporary)
                judge_dir = root / "judge"
                judge_dir.mkdir()
                selection, stop = _select(row, text, tuple(bank), judge_dir, encode, result)
                _write(directory / "retrieval.json", {key: result[key] for key in result if key in (
                    "bank_before", "ranked", "selected", "selection_status", "applicability",
                    "applicability_request_sha256", "applicability_role",
                )})
                card = None
                if stop is None:
                    card, stop = _solve(row, text, spec, root / "repository", directory,
                                        selection, result, observer, deadlines)
            result["stop"] = stop
            _write(directory / "result.json", result)
            if card is not None:
                bank.append(card)
            rows.append(result)
            active = None
            print(canonical({**_key(row), "target": (result["checks"] or {}).get("target"),
                             "regression": (result["checks"] or {}).get("regression"),
                             "received_prior": bool(result["selected"] and len(result["delivered"]) == 2
                                                    and all(result["delivered"].values())),
                             "bank_after": len(bank), "stop": stop}), flush=True)
            if stop:
                status = stop
                break
    except (Exception, SystemExit) as exc:
        status, error = "stopped_execution_exception", type(exc).__name__
        print(canonical({"status": status, "error_type": error, "registered_case": active}), flush=True)
    finally:
        for process in tuple(_ACTIVE_PROCESSES):
            _kill_owned(process)
    receipt = {"schema": SCHEMA, "provider": "codex", "plan_sha256": plan_sha, "status": status,
               "registered_case": active, "error_type": error, "rows": rows}
    path = output / "receipt.json"
    _write(path, receipt)
    print(canonical({"status": status, "terminal_rows": len(rows), "receipt_sha256": _sha(path.read_bytes())}))
    return int(status != "completed")


def close(frozen, plan_sha, receipt_path, receipt_sha, exit_code, output):
    from .sequence_report import write_report

    receipt_path = repo_pair_absence._ordinary_path(receipt_path)
    receipt = repo_pair._read_bound(receipt_path, receipt_sha)
    native = receipt_path.parent
    request = repo_pair_absence._metadata(native / "request.json")
    if (receipt["schema"] != request["schema"] or receipt["schema"] != SCHEMA
            or receipt["provider"] != "codex" or request["provider"] != "codex"
            or receipt["plan_sha256"] != plan_sha or request["plan_sha256"] != plan_sha
            or exit_code != int(receipt["status"] != "completed")):
        raise ValueError("receipt does not match observed process exit and plan")
    roles, names = [], []
    for row in receipt["rows"]:
        directory = _directory(native, row)
        if row != repo_pair_absence._metadata(directory / "result.json"):
            raise ValueError("global and per-task receipt differ")
        roles.extend(row["roles"].values())
        roles.extend(row[key] for key in ("applicability_role", "capture_role") if key in row)
        if row["checks"] is not None:
            if row["checks"] != repo_pair_absence._metadata(directory / "evaluation/result.json"):
                raise ValueError("evaluator evidence differs")
            names.extend(item["name"] for item in row["checks"]["owned_evaluator_cleanup"])
    if len(names) != len(set(names)) or any(not repo_pair_absence.EVALUATOR.fullmatch(name) for name in names):
        raise ValueError("native evaluator IDs differ")
    docker = repo_pair_absence._observe_docker(sorted(names))
    verified = (receipt["registered_case"] is None and all(role["owned_process_group_absent"] for role in roles)
                and docker["status"] in ("absent", "no_journaled_names"))
    destination = repo_pair._new_output(output)
    _write(destination / "closure.json", {"plan_sha256": plan_sha, "receipt_sha256": receipt_sha,
           "controller_exit": exit_code, "owned_absence_verified": verified, "exact_evaluators": names,
           "docker": docker, "registered_case": receipt["registered_case"]})
    write_report(destination, frozen, receipt)
    return int(not verified)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "run", "close"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-sha256")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--receipt-sha256")
    parser.add_argument("--exit-code", type=int)
    args = parser.parse_args()
    if args.action == "plan":
        manifest = plan()
        path = repo_pair._new_output(args.output) / "plan.json"
        _write(path, manifest)
        print(canonical({"tasks": len(manifest["cases"]), "plan_sha256": _sha(path.read_bytes())}))
        return 0
    if not args.plan or not args.plan_sha256:
        parser.error("run and close require --plan and --plan-sha256")
    frozen = repo_pair._read_bound(args.plan, args.plan_sha256)
    if args.action == "run":
        return run(frozen, args.plan_sha256, args.output)
    if not args.receipt or not args.receipt_sha256 or args.exit_code is None:
        parser.error("close requires --receipt, --receipt-sha256 and --exit-code")
    return close(frozen, args.plan_sha256, args.receipt, args.receipt_sha256, args.exit_code, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
