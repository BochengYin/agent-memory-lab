"""Run a frozen nine-repository, two-provider memory-card cap comparison."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import signal
import tempfile
import time

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from tools.rsi_memory_study.five_repo_inventory import load_extension
from tools.rsi_memory_study.multirepo_inventory import repo_spec
from tools.rsi_memory_study.prepare_multirepo_codex import _public_candidate

from .loop import canonical, digest, parse_json
from .matrix_decision import ARMS, summarize
from .native_eval import _ACTIVE_PROCESSES, _interrupted, _kill_owned, _sha, _write
from .policy import BASE_POLICY, packets, select
from .repo_eval import (
    EXTENSION, EXTENSION_SHA256, REVIEW_RESERVE_SECONDS, SOLVER_SECONDS, TEST_SECONDS,
    _case, _codec, _new_output, _tree_sha,
)

SCHEMA = "memory-rule-search.real-repository-card-cap/v1"
POLICIES = {arm: {**BASE_POLICY, "max_cards": cap} for arm, cap in zip(ARMS, (1, 2))}
POLICY_SHA256 = {arm: digest(policy) for arm, policy in POLICIES.items()}
PROVIDERS = ("codex", "claude")
REPOSITORIES = (
    "xarray", "pandas", "sympy", "sphinx", "pytest", "pylint",
    "scikit-learn", "matplotlib", "astropy",
)
_SOURCE_NAMES = (
    "repo_matrix.py", "matrix_decision.py", "repo_matrix_history.py",
    "repo_matrix_solvers.py", "repo_checks.py", "matplotlib_evidence_view.py",
    "repo_eval.py", "policy.py", "native_eval.py",
)


def _source_pins():
    directory = Path(__file__).resolve().parent
    return {name: _sha((directory / name).read_bytes()) for name in _SOURCE_NAMES}


def _tree(spec, path):
    return _tree_sha(spec, path) if spec.task_environment_manifest_path else candidate_tree_sha256(path)


def _checkout(spec, task, target):
    _public_candidate(spec, task, target)
    shutil.rmtree(target / ".git")  # Only the just-created local clone is affected.
    return _tree(spec, target)


def _selection(item):
    return {
        "card_sha256s": [card.content_sha256 for card in item.cards],
        "card_source_ids": [card.source_task_id for card in item.cards],
        "body_sha256": _sha(item.body.encode("utf-8")),
        "body_bytes": len(item.body.encode("utf-8")),
    }


def _prepare():
    from .repo_matrix_history import load_history, plan_cases

    rows = plan_cases()
    planned = {(row["repo_id"], row["provider"]): row for row in rows}
    ordering = [(repo, provider) for repo in REPOSITORIES for provider in PROVIDERS]
    if len(rows) != len(ordering) or set(planned) != set(ordering):
        raise ValueError("exactly nine repositories and both providers are required")
    encode = _codec()
    cases = []
    for repo, provider in ordering:
        row = planned[repo, provider]
        task = row["task_id"]
        spec, text, public = _case(repo, task)
        bank, provenance = load_history(repo, provider, task)
        choices = {arm: select(policy, bank, text, encode) for arm, policy in POLICIES.items()}
        meta = {**public, "repo_id": repo, "provider": provider, "case_id": f"{repo}/{provider}/{task}",
                "selection_reason": row["selection_reason"], "history": provenance,
                "selection": {arm: _selection(result) for arm, result in choices.items()}}
        cases.append((spec, text, meta, choices))
    return cases


def build_plan(output):
    from .repo_matrix_solvers import MODEL_SETTINGS

    cases = _prepare()
    plan = {
        "schema": SCHEMA, "source_pins": _source_pins(),
        "repository_extension_sha256": EXTENSION_SHA256,
        "cases": [meta for _, _, meta, _ in cases],
        "policies": POLICIES, "policy_sha256s": POLICY_SHA256,
        "models": MODEL_SETTINGS, "solver_seconds": SOLVER_SECONDS, "evaluation_seconds": TEST_SECONDS,
        "regression_decision_weight": "observation_only", "stop_rule": "global_on_confirmed_credit_exhaustion",
    }
    output = _new_output(output)
    _write(output / "plan.json", plan)
    return {"schema": SCHEMA, "plan_sha256": _sha((output / "plan.json").read_bytes()),
            "cases": len(cases), "provider_called": False}


def _read_bound(path, sha):
    raw = path.read_bytes()
    if _sha(raw) != sha:
        raise ValueError("artifact differs from its frozen digest")
    return parse_json(raw)


def _plan(path, sha):
    value = _read_bound(path, sha)
    if value["schema"] != SCHEMA or value["source_pins"] != _source_pins():
        raise ValueError("plan or runner source differs")
    return value


def _checks(spec, case, candidate, output):
    from .repo_checks import run_checks

    return run_checks(spec.repo_id, case["task_id"], candidate, output,
                      extension_manifest=EXTENSION, extension_sha256=EXTENSION_SHA256,
                      evaluation_timeout_seconds=TEST_SECONDS, target_only_evidence=True)


def _base_key(case):
    return case["repo_id"] + "-" + case["task_id"]


def controls(plan, plan_sha, output, *, reuse=None):
    """Run provider-free baseline T/R once per distinct real code task."""
    output = _new_output(output)
    _write(output / "request.json", {"plan_sha256": plan_sha, "provider_called": False})
    done, prior = reuse if reuse else ({}, None)
    for case in plan["cases"]:
        key = _base_key(case)
        if key in done:
            continue
        spec = repo_spec(case["repo_id"])
        with tempfile.TemporaryDirectory(prefix="rsi-repo-cap-base-") as temp:
            candidate = Path(temp) / "repository"
            before = _checkout(spec, case["task_id"], candidate)
            result = _checks(spec, case, candidate, output / key)
            if before != _tree(spec, candidate) or plan["source_pins"] != _source_pins():
                raise ValueError("baseline or evaluator source changed")
        done[key] = {"repo_id": spec.repo_id, "task_id": case["task_id"],
                     "base_tree_sha256": before, "checks": result}
    receipt = {"schema": SCHEMA, "plan_sha256": plan_sha, "provider_called": False, "bases": done,
               "reuse": prior}
    _write(output / "receipt.json", receipt)
    return {"plan_sha256": plan_sha, "bases": len(done),
            "known_target": sum(row["checks"]["target"] is not None for row in done.values()),
            "receipt_sha256": _sha((output / "receipt.json").read_bytes())}


def _load_controls(path, sha, plan_sha):
    receipt = _read_bound(path, sha)
    if receipt["schema"] != SCHEMA or receipt["plan_sha256"] != plan_sha or receipt["provider_called"] is not False:
        raise ValueError("baseline provenance differs")
    return receipt["bases"]


def _reuse_controls(plan, prior_plan_path, prior_plan_sha, receipt_path, receipt_sha):
    old_plan = _read_bound(prior_plan_path, prior_plan_sha)
    if {k: v for k, v in old_plan.items() if k != "source_pins"} != {
        k: v for k, v in plan.items() if k != "source_pins"
    }:
        raise ValueError("baseline reuse requires identical cases and experiment settings")
    old_bases = _load_controls(receipt_path, receipt_sha, prior_plan_sha)
    retained = {}
    for key in {_base_key(case) for case in plan["cases"]}:
        row = old_bases[key]
        check = row["checks"]
        if check["target"] is None:
            if row["repo_id"] != "matplotlib" or check["failure_phase"] != "registered_environment_metadata":
                raise ValueError("only the audited Matplotlib metadata failure is eligible to retry")
            continue
        old_result = receipt_path.parent / key / "result.json"
        if (parse_json(old_result.read_bytes()) != check
                or check["adapter_sha256"] != old_plan["source_pins"]["repo_checks.py"]
                or not all(value is True for value in check["lifecycle"].values())
                or check["commitments"]["supplied_candidate_sha256"] != row["base_tree_sha256"]):
            raise ValueError("retained baseline lacks its original verified evidence")
        retained[key] = row
    prior = {"plan_sha256": prior_plan_sha, "receipt_sha256": receipt_sha,
             "retained_bases": sorted(retained),
             "new_baseline_scope": "Matplotlib pre-evaluator metadata failures only"}
    return retained, prior


def _run_arm(spec, case, task, arm, selection, baseline, out):
    from .repo_matrix_solvers import run_role

    out.mkdir()
    _write(out / "request.json", {"case_id": case["case_id"], "arm": arm,
                                  "policy_sha256": POLICY_SHA256[arm],
                                  "base_tree_sha256": baseline["base_tree_sha256"],
                                  "selection": _selection(selection)})
    roles = []
    checks = None
    candidate_sha = None
    with tempfile.TemporaryDirectory(prefix="rsi-repo-cap-solver-") as temp:
        workspace = Path(temp) / "repository"
        if _checkout(spec, case["task_id"], workspace) != baseline["base_tree_sha256"]:
            raise ValueError("solver starting tree differs from the controlled baseline")
        role_memory = packets(POLICIES[arm], selection)
        started = time.monotonic()
        for role in ("implementation", "review"):
            remaining = SOLVER_SECONDS - (time.monotonic() - started)
            if remaining <= 0:
                break
            cap = SOLVER_SECONDS - REVIEW_RESERVE_SECONDS if role == "implementation" else SOLVER_SECONDS
            terminal = run_role(case["provider"], workspace, task, role, role_memory[role], min(remaining, cap))
            roles.append(terminal)
            if terminal.get("stop_cause") == "provider_credit_exhausted" or not all(terminal.get(key) is True for key in (
                "completed", "stdin_submitted", "owned_process_group_absent",
            )):
                break
        if len(roles) == 2 and all(all(role.get(key) is True for key in (
            "completed", "stdin_submitted", "owned_process_group_absent",
        )) for role in roles):
            candidate_sha = _tree(spec, workspace)
            checks = _checks(spec, case, workspace, out / "evaluation")
            if _tree(spec, workspace) != candidate_sha:
                raise ValueError("scored repository changed during independent evaluation")
    result = {"case_id": case["case_id"], "arm": arm, "roles": roles, "checks": checks,
              "candidate_tree_sha256": candidate_sha, "base_tree_sha256": baseline["base_tree_sha256"],
              "policy_sha256": POLICY_SHA256[arm]}
    _write(out / "result.json", result)
    return result


def _close(out, plan, plan_sha, baselines, results, status):
    baseline_by_case = {case["case_id"]: baselines[_base_key(case)]["checks"]
                        for case in plan["cases"] if _base_key(case) in baselines}
    summary = summarize(plan["cases"], baseline_by_case, results, run_closed=status == "completed")
    receipt = {"schema": SCHEMA, "status": status, "plan_sha256": plan_sha,
               "results": results, "summary": summary}
    _write(out / "receipt.json", receipt)
    return {"status": status, "graded_arms": sum(row["checks"] is not None
                and row["checks"]["target"] is not None for row in results),
            "summary": {k: v for k, v in summary.items() if k != "rows"}}


def run(plan, plan_sha, bases, controls_sha, output):
    prepared = _prepare()
    if [meta for _, _, meta, _ in prepared] != plan["cases"] or plan["source_pins"] != _source_pins():
        raise ValueError("frozen public tasks, history, policies, or sources changed")
    output = _new_output(output)
    _write(output / "request.json", {"plan_sha256": plan_sha, "controls_sha256": controls_sha})
    results = []
    unavailable = False
    for index, (spec, task, case, choices) in enumerate(prepared):
        base = bases.get(_base_key(case))
        if base is None or base["checks"]["target"] is None:
            unavailable = True
            continue
        case_dir = output / f'{case["repo_id"]}-{case["provider"]}-{case["task_id"]}'
        case_dir.mkdir()
        order = ARMS if (index // len(PROVIDERS) + index) % 2 == 0 else ARMS[::-1]
        for arm in order:
            if plan["source_pins"] != _source_pins():
                raise ValueError("paired source changed before execution")
            result = _run_arm(spec, case, task, arm, choices[arm], base, case_dir / arm)
            results.append(result)
            if any(role.get("stop_cause") == "provider_credit_exhausted" for role in result["roles"]):
                return _close(output, plan, plan_sha, bases, results, "stopped_credit_exhausted")
            if plan["source_pins"] != _source_pins():
                raise ValueError("paired source changed during execution")
            if result["checks"] and result["checks"]["adapter_sha256"] != plan["source_pins"]["repo_checks.py"]:
                raise ValueError("actual evaluator adapter differs")
            if result["checks"] is None or result["checks"]["target"] is None:
                return _close(output, plan, plan_sha, bases, results, "stopped_unscored_evidence")
    status = "incomplete_baseline_evidence" if unavailable else "completed"
    return _close(output, plan, plan_sha, bases, results, status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    for command in ("plan", "controls", "repair-controls", "run"):
        cli = modes.add_parser(command)
        cli.add_argument("--output", required=True, type=Path)
        if command != "plan":
            cli.add_argument("--plan", required=True, type=Path)
            cli.add_argument("--plan-sha256", required=True)
        if command == "run":
            cli.add_argument("--controls-receipt", required=True, type=Path)
            cli.add_argument("--controls-sha256", required=True)
        if command == "repair-controls":
            cli.add_argument("--prior-plan", required=True, type=Path)
            cli.add_argument("--prior-plan-sha256", required=True)
            cli.add_argument("--prior-controls", required=True, type=Path)
            cli.add_argument("--prior-controls-sha256", required=True)
    args = parser.parse_args()
    load_extension(EXTENSION, EXTENSION_SHA256)
    if args.command == "plan":
        result = build_plan(args.output)
    else:
        plan = _plan(args.plan, args.plan_sha256)
        if args.command == "controls":
            result = controls(plan, args.plan_sha256, args.output)
        elif args.command == "repair-controls":
            retained = _reuse_controls(plan, args.prior_plan, args.prior_plan_sha256,
                                       args.prior_controls, args.prior_controls_sha256)
            result = controls(plan, args.plan_sha256, args.output, reuse=retained)
        else:
            base = _load_controls(args.controls_receipt, args.controls_sha256, args.plan_sha256)
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, _interrupted)
            try:
                result = run(plan, args.plan_sha256, base, args.controls_sha256, args.output)
            finally:
                for process in tuple(_ACTIVE_PROCESSES):
                    _kill_owned(process)
    print(canonical(result))
    return int("status" in result and result["status"] != "completed")


if __name__ == "__main__":
    raise SystemExit(main())
