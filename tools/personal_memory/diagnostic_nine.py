"""Run a new diagnostic-policy arm on each of the nine approved Codex tasks."""

from __future__ import annotations

import argparse
import os
import signal
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import render_lessons_prompt
from tools.memory_rule_search import repo_pair, selection_trial
from tools.memory_rule_search.loop import canonical, digest
from tools.memory_rule_search.native_eval import _ACTIVE_PROCESSES, _interrupted, _kill_owned, _sha, _write
from tools.memory_rule_search.policy import Selection
from tools.memory_rule_search.repo_eval import ROOT, SOLVER_SECONDS, TEST_SECONDS
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS

from . import nine_repo_rerun as previous
from .ranking import RecallPolicy, recall_ranked
from .retrieval import Evidence, TaskContext, retrieve
from .v2 import from_card

SCHEMA = "memory-rule-search.codex-nine-repo-diagnostic/v1"
ARM = "candidate"
DIAGNOSIS = ROOT / "artifacts/memory-rule-search/personal-memory-diagnostic-rsi-20261124-001/report.json"


def _pins():
    return {**previous._pins(), **{
        name: _sha(Path(__file__).with_name(name).read_bytes())
        for name in ("diagnostic_nine.py", "ranking.py", "recall_rsi.py")
    }}


def _select(case, policy, encode, budget):
    previous_cards, review = previous._choose(case)
    quote = review["quote"]
    question = case.question
    if len(question.encode("utf-8")) <= 16_384:
        objective, excerpts = question, ()
    else:
        start = question.index(quote)
        end = start + len(quote)
        objective = "\n".join(question.splitlines()[:6])
        excerpts = (Evidence("public-issue", "documentation", case.original["task_id"],
                             question[max(0, start - 480):end + 480]),)
    context = TaskContext(case.original["repo_id"], case.original["task_id"],
                          case.original["repository_revision"], objective, excerpts)
    approved = [card for card in case.bank if card.content_sha256 in case.approved]
    records = {from_card(card, context.repository, "repository"): card for card in approved}
    request = recall_ranked(records, context, policy=policy)
    assessment = review["requested_assessments"]
    if request.request_sha256 != assessment["request_sha256"]:
        raise ValueError("changed request needs its own applicability assessment")
    result = retrieve(request, assessment, limit=1)
    by_id = {record.memory_id: card for record, card in records.items()}
    chosen = tuple(by_id[entry["memory_id"]] for entry in result["selected"])
    if chosen != tuple(previous_cards):
        raise ValueError("new selection disagrees with the approved applicability review")
    body = render_lessons_prompt(chosen, question) if chosen else ""
    if len(encode(body)) > budget:
        raise ValueError("new role prompt exceeds the frozen memory budget")
    return Selection(cards=chosen, body=body), request.request_sha256


def prepare():
    context = selection_trial.scope()
    prior_plan = repo_pair._read_bound(selection_trial.PREVIOUS / "round-001-plan/plan.json",
                                      selection_trial.PREVIOUS_PLAN_SHA)
    previous_cases = {row["case_id"]: row for row in prior_plan["cases"]}
    diagnosis_sha = _sha(DIAGNOSIS.read_bytes())
    diagnosis = repo_pair._read_bound(DIAGNOSIS, diagnosis_sha)["diagnosis"]["reference_replay"]
    if diagnosis["setting"] != "prioritize_references" or diagnosis["adopted"] is not False:
        raise ValueError("expected the diagnostics-first reference challenger")
    policy = RecallPolicy.from_dict(diagnosis["policy"])
    packet_policy = context.initial_rule
    plan = {
        "schema": SCHEMA, "provider": "codex", "model": MODEL_SETTINGS["codex"],
        "solver_seconds": SOLVER_SECONDS, "evaluation_seconds": TEST_SECONDS,
        "regression_decision_weight": "observation_only",
        "source_pins": _pins(), "source_runner_pins": context.source_runner_pins,
        "baseline_plan_sha256": selection_trial.PREVIOUS_PLAN_SHA,
        "baseline_receipt_sha256": selection_trial.PREVIOUS_RECEIPT_SHA,
        "baseline_absence_sha256": selection_trial.PREVIOUS_ABSENCE_SHA,
        "diagnosis_sha256": diagnosis_sha, "recall_policy": diagnosis["policy"],
        "policies": {ARM: packet_policy}, "policy_sha256s": {ARM: digest(packet_policy)},
        "unrepaired_controls": {}, "cases": [],
    }
    inputs = {}
    for case in context.cases:
        case_id = case.original["case_id"]
        old = previous_cases[case_id]
        base = context.bases[case_id]
        selection, request_sha = _select(case, policy, context.encode, packet_policy["proxy_token_budget"])
        exposure = repo_pair._packet_evidence(packet_policy, selection, case.question)
        row = {key: case.original[key] for key in (
            "case_id", "repo_id", "task_id", "provider", "task_sha256", "public_bundle_sha256",
        )}
        row["base_tree_sha256"] = base["base_tree_sha256"]
        if any(old[key] != value for key, value in row.items()):
            raise ValueError("prior comparison task/input base differs from the approved one")
        row.update(arm_order=[ARM], exposure={"incumbent": old["exposure"]["incumbent"], ARM: exposure},
                   applicability_request_sha256=request_sha)
        plan["cases"].append(row)
        plan["unrepaired_controls"][case_id] = {key: base["checks"][key] for key in ("target", "regression")}
        inputs[case_id] = (case, selection, base["checks"])
    return plan, inputs


def run(plan, plan_sha, output):
    expected, inputs = prepare()
    if plan != expected:
        raise ValueError("new plan or approved inputs have changed")
    output = repo_pair._new_output(output)
    _write(output / "request.json", {"plan_sha256": plan_sha, "provider": "codex", "os_pid": os.getpid()})
    observer = repo_pair._helper("credit_role_v3.py")
    deadlines = repo_pair._helper("continue-003.py")
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _interrupted)
    results, budget = [], []
    status, error, registered, directory = "completed", None, None, None
    try:
        for row in plan["cases"]:
            if _pins() != plan["source_pins"]:
                raise ValueError("experiment source changed")
            case_id = row["case_id"]
            case, selection, baseline = inputs[case_id]
            parent = output / row["repo_id"]
            parent.mkdir()
            directory = parent / ARM
            registered = {"case_id": case_id, "arm": ARM}
            result = repo_pair._arm(plan, row, case.spec, case.question, ARM, selection,
                                    baseline, directory, observer.run_role)
            results.append(result)
            stop = selection_trial._unscored_status(result, deadlines)
            if stop == "budget_unknown":
                budget.append(registered)
            registered = None
            print(canonical({"case_id": case_id, "status": stop or "scored"}), flush=True)
            if stop and stop != "budget_unknown":
                status = stop
                break
    except (Exception, SystemExit) as exc:
        status, error = "stopped_execution_exception", type(exc).__name__
        print(canonical({"error_type": error, "active_arm": registered}), flush=True)
    finally:
        for process in tuple(_ACTIVE_PROCESSES):
            _kill_owned(process)
    if directory is None or not (directory / "request.json").is_file():
        registered = None
    receipt = {"schema": SCHEMA, "plan_sha256": plan_sha, "provider": "codex", "status": status,
               "results": results, "budget_unknown": budget, "registered_unclosed_arm": registered,
               "error_type": error}
    _write(output / "receipt.json", receipt)
    print(canonical({"status": status, "attempted": len(results),
                     "receipt_sha256": _sha((output / "receipt.json").read_bytes())}))
    return int(status != "completed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "run"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-sha256")
    args = parser.parse_args()
    if args.action == "plan":
        plan, _ = prepare()
        path = repo_pair._new_output(args.output) / "plan.json"
        _write(path, plan)
        print(canonical({"cases": len(plan["cases"]), "plan_sha256": _sha(path.read_bytes())}))
        return 0
    if args.plan is None or args.plan_sha256 is None:
        parser.error("run needs --plan and --plan-sha256")
    return run(repo_pair._read_bound(args.plan, args.plan_sha256), args.plan_sha256, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
