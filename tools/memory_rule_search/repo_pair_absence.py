"""Independently query the exact Docker names journaled by a closed Codex round."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


SCHEMA = "memory-rule-search.codex-nine-repo-single-rule/v1"
AUDIT_SCHEMA = "memory-rule-search.codex-nine-repo-owned-absence/v1"
REPOSITORIES = (
    "xarray", "pandas", "sympy", "sphinx", "pytest", "pylint",
    "scikit-learn", "matplotlib", "astropy",
)
ARMS = {"incumbent", "candidate"}
ROLES = ("implementation", "review")
HASH = re.compile(r"[0-9a-f]{64}\Z")
EVALUATOR = re.compile(r"agent-memory-lab-evaluator-[0-9a-f]{32}\Z")
ARTIFACT_ROOT = Path(__file__).resolve().parents[2] / "artifacts/memory-rule-search"


def _metadata(path, *, digest=None, optional=False):
    path = _ordinary_path(path)
    if optional and not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("bounded regular metadata required")
    raw = path.read_bytes()
    if digest is not None and hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("metadata differs from its pinned SHA-256")
    value = json.loads(raw)
    if type(value) is not dict:
        raise ValueError("metadata object required")
    return value


def _ordinary_path(path):
    absolute = Path(path).absolute()
    if (not absolute.is_relative_to(ARTIFACT_ROOT) or ".." in absolute.parts
            or any(part.is_symlink() for part in (absolute, *absolute.parents))):
        raise ValueError("ordinary experiment metadata path required")
    return absolute


def _schedule(plan):
    if plan.get("schema") != SCHEMA or plan.get("provider") != "codex":
        raise ValueError("frozen Codex round plan required")
    cases = plan["cases"]
    if tuple(case["repo_id"] for case in cases) != REPOSITORIES:
        raise ValueError("expected the nine registered repositories in plan order")
    slots = []
    for case in cases:
        if (case["provider"] != "codex"
                or case["case_id"] != f'{case["repo_id"]}/codex/{case["task_id"]}'
                or len(case["arm_order"]) != 2 or set(case["arm_order"]) != ARMS):
            raise ValueError("invalid case identity or arm ordering")
        slots.extend((case, arm) for arm in case["arm_order"])
    return slots


def _arm_audit(run, plan, case, arm, result):
    directory = run / case["repo_id"] / arm
    expected = {"case_id": case["case_id"], "arm": arm,
                "base_tree_sha256": case["base_tree_sha256"],
                "policy_sha256": plan["policy_sha256s"][arm], "exposure": case["exposure"][arm]}
    if _metadata(directory / "request.json") != expected:
        raise ValueError("arm registration differs from its frozen plan")
    terminals = [row for role in ROLES
                 if (row := _metadata(directory / f"{role}.json", optional=True)) is not None]
    if [row["role"] for row in terminals] != list(ROLES[:len(terminals)]):
        raise ValueError("unexpected native role order")
    roles = []
    for row in terminals:
        if (row["provider"] != "codex" or row["model"] != plan["model"]["model"]
                or row["effort"] != plan["model"]["effort"]
                or type(row["owned_process_group_absent"]) is not bool):
            raise ValueError("native role receipt identity or owned closure differs")
        roles.append({"role": row["role"], "terminal_reported_group_absent": row["owned_process_group_absent"],
                      "stop_cause": row["stop_cause"]})

    evaluation = directory / "evaluation"
    checks = _metadata(evaluation / "result.json", optional=True)
    if result is not None:
        if (any(result.get(key) != value for key, value in expected.items())
                or _metadata(directory / "result.json") != result
                or terminals != result["roles"] or checks != result["checks"]):
            raise ValueError("arm or evaluator evidence differs from the terminal receipt")
        if checks is None and (evaluation / "request.json").exists():
            raise ValueError("a normally closed unscored arm has unexpected evaluation registration")

    containers = []
    if checks is not None:
        if (checks["repo_id"] != case["repo_id"] or checks["task_id"] != case["task_id"]
                or checks["adapter_sha256"] != plan["source_runner_pins"]["repo_checks.py"]
                or checks["provider_called"] is not False):
            raise ValueError("evaluator receipt does not belong to the registered arm")
        for row in checks["owned_evaluator_cleanup"]:
            name, container_id = row["name"], row["container_id"]
            if (type(name) is not str or not EVALUATOR.fullmatch(name)
                    or type(row["created"]) is not bool or type(row["removed"]) is not bool
                    or (container_id is None and row["created"])
                    or (container_id is not None and (type(container_id) is not str
                                                       or not HASH.fullmatch(container_id)))):
                raise ValueError("invalid owned evaluator identity or cleanup record")
            containers.append({"name": name, "container_id": container_id,
                               "terminal_reported_removed": row["removed"]})
    return {"case_id": case["case_id"], "arm": arm, "terminal_arm_result": result is not None,
            "evaluator_result_observed": checks is not None, "role_terminals": roles,
            "journaled_evaluators": containers}


def _observe_docker(names, *, run=subprocess.run):
    """Check an anchored set of exact names in one bounded, read-only query."""
    if not names:
        return {"status": "no_journaled_names", "present_names": [], "exit_code": None}
    name_filter = "name=^/?(" + "|".join(re.escape(name) for name in names) + ")$"
    command = ("docker", "container", "ls", "--all", "--filter", name_filter,
               "--format", "{{.Names}}")
    try:
        query = run(command, capture_output=True, text=True, encoding="utf-8", timeout=10)
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
        return {"status": "query_error", "present_names": None, "exit_code": None,
                "error_type": type(error).__name__}
    if query.returncode != 0 or query.stderr.strip():
        return {"status": "query_error", "present_names": None, "exit_code": query.returncode,
                "stderr_bytes": len(query.stderr.encode("utf-8"))}
    present = query.stdout.splitlines()
    if len(set(present)) != len(present) or not set(present) <= set(names):
        return {"status": "unexpected_query_output", "present_names": None, "exit_code": 0}
    return {"status": "found" if present else "absent", "present_names": sorted(present), "exit_code": 0}


def audit(plan_path, plan_sha, receipt_path, receipt_sha, controller_os_exit, *, docker_run=subprocess.run):
    for value in (plan_sha, receipt_sha):
        if type(value) is not str or not HASH.fullmatch(value):
            raise ValueError("exact SHA-256 input required")
    if type(controller_os_exit) is not int:
        raise ValueError("externally observed controller OS exit required")
    plan_path = _ordinary_path(plan_path)
    if plan_path.name != "plan.json":
        raise ValueError("frozen round plan path required")
    plan = _metadata(plan_path, digest=plan_sha)
    receipt_path = _ordinary_path(receipt_path)
    if receipt_path.name != "receipt.json":
        raise ValueError("native receipt path required")
    receipt = _metadata(receipt_path, digest=receipt_sha)
    run = receipt_path.parent
    request = _metadata(run / "request.json")
    if (receipt.get("schema") != SCHEMA or receipt.get("provider") != "codex"
            or receipt.get("plan_sha256") != plan_sha or request.get("plan_sha256") != plan_sha
            or request.get("provider") != "codex" or type(request.get("os_pid")) is not int
            or request["os_pid"] <= 0):
        raise ValueError("native request or receipt is outside the frozen plan")
    schedule = _schedule(plan)
    observed = [(row["case_id"], row["arm"]) for row in receipt["results"]]
    expected = [(case["case_id"], arm) for case, arm in schedule]
    unclosed = receipt.get("registered_unclosed_arm")
    if (observed != expected[:len(observed)] or (unclosed is not None and
            (len(observed) == len(expected)
             or (unclosed["case_id"], unclosed["arm"]) != expected[len(observed)]))):
        raise ValueError("native observations are outside the ordered round")
    status = receipt["status"]
    allowed_statuses = {"completed", "stopped_credit_exhausted", "stopped_unscored_evidence",
                        "stopped_execution_exception"}
    if (status not in allowed_statuses or (unclosed is not None and status != "stopped_execution_exception")
            or (status == "completed" and observed != expected)):
        raise ValueError("native status does not match its registered work")
    audited = [_arm_audit(run, plan, case, arm, result)
               for (case, arm), result in zip(schedule, receipt["results"])]
    if unclosed is not None:
        case, arm = schedule[len(observed)]
        audited.append(_arm_audit(run, plan, case, arm, None))
    roles = [row for details in audited for row in details["role_terminals"]]
    names = [row["name"] for details in audited for row in details["journaled_evaluators"]]
    if len(set(names)) != len(names):
        raise ValueError("an evaluator name appears in more than one arm record")
    docker = _observe_docker(sorted(names), run=docker_run)
    named_absence = docker["status"] in {"absent", "no_journaled_names"}
    groups_absent = all(row["terminal_reported_group_absent"] for row in roles)
    os_status_matches = controller_os_exit == int(status != "completed")
    return {
        "schema": AUDIT_SCHEMA, "plan_sha256": plan_sha, "native_receipt_sha256": receipt_sha,
        "native_status": status, "controller_pid": request["os_pid"],
        "controller_os_exit": controller_os_exit, "controller_os_exit_matches_status": os_status_matches,
        "closure_status": "observed" if named_absence and groups_absent and os_status_matches
        and status != "stopped_execution_exception" else "incomplete",
        "native_group_absence_scope": "native_role_terminal_receipts_only",
        "native_role_terminal_count": len(roles), "all_recorded_native_groups_absent": groups_absent,
        "registered_unclosed_arm": unclosed, "audited_arms": audited,
        "journaled_evaluator_names": sorted(names), "docker_exact_name_query": docker,
        "exact_journaled_evaluator_containers_absent": sorted(names) if named_absence else None,
        "scope_limitations": ["Docker scope is limited to exact owned names from evaluator result metadata.",
                              "No claim about unjournaled containers or native groups lacking a terminal receipt.",
                              "The controller exit code is supplied by the observer that waited for the process."],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--controller-os-exit", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = _ordinary_path(args.output)
    if output.exists():
        raise FileExistsError("closure output already exists")
    result = audit(args.plan, args.plan_sha256, args.receipt, args.receipt_sha256, args.controller_os_exit)
    with output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        handle.write("\n")
    print(json.dumps({"closure_status": result["closure_status"], "native_status": result["native_status"],
                      "journaled_evaluator_names": len(result["journaled_evaluator_names"]),
                      "receipt_sha256": hashlib.sha256(output.read_bytes()).hexdigest()}, sort_keys=True))
    return int(result["closure_status"] != "observed")


if __name__ == "__main__":
    raise SystemExit(main())
