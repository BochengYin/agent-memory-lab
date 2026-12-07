"""Run the next single-rule Codex comparison on the frozen nine public tasks."""

from __future__ import annotations

import argparse
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import signal
import sys
import tempfile
import time

from .loop import canonical, digest, parse_json
from .native_eval import _ACTIVE_PROCESSES, _interrupted, _kill_owned, _role_prompt, _sha, _write
from .policy import packets, select
from .repo_eval import ROOT, REVIEW_RESERVE_SECONDS, SOLVER_SECONDS, TEST_SECONDS, _case, _codec
from .repo_matrix import (
    EXTENSION, EXTENSION_SHA256, REPOSITORIES, POLICY_SHA256, POLICIES,
    _base_key, _checkout, _checks, _load_controls, _new_output, _plan, _read_bound,
    _selection, _tree, load_extension,
)
from .repo_matrix_history import load_history
from .repo_matrix_solvers import MODEL_SETTINGS
from .repo_pair_proposal import choose_proposal
from .repo_pair_results import render, summarize


HISTORY = ROOT / "artifacts/memory-rule-search/card-cap-nine-repos-20261121-001"
SOURCE_PLAN_SHA = "e90af538c54cecb3533e414b1aa84208ace58cdc1c5a9b7a435a1119923779f1"
CONTROLS_SHA = "b7e3bfc87c384169905bc5e3c68a5861f0348b9f017f8c611174b85ae6105c07"
PRECEDING_RESULT_SHA = "b5804d86a7615409e8a76bb55c3ab6d6b7fab257c7fa809a5e49c59e708e9479"
PRECEDING_ABSENCE_SHA = "b3600f3782778f3a949f8e6a3e767b2fe0dd460244587f8f9bbfd85b2f6ba858"
HELPER_ROOT = Path(__file__).with_name("_campaign_helpers")
HELPERS = {
    "continue-003.py": "7a61d852fc05461418dc2015e5fc6c7f29ef58a1f1c1c8a6ec95dfa5a33059ae",
    "credit_role_v3.py": "8b2e279f3e0b19cbf7bfd4327ff3861ee6c311ebdc123c551b05619b1de75fa4",
}
SCHEMA = "memory-rule-search.codex-nine-repo-single-rule/v1"
ARMS = ("incumbent", "candidate")
ROLES = ("implementation", "review")


def _source_pins():
    names = ("repo_pair.py", "repo_pair_proposal.py", "repo_pair_results.py", "proposer.py",
             "repo_history.py", "loop.py")
    source = {name: _sha(Path(__file__).with_name(name).read_bytes()) for name in names}
    for name, expected in HELPERS.items():
        if _sha((HELPER_ROOT / name).read_bytes()) != expected:
            raise ValueError("pinned helper differs")
    return source


def _helper(filename):
    path = HELPER_ROOT / filename
    if _sha(path.read_bytes()) != HELPERS[filename]:
        raise ValueError("pinned helper differs")
    spec = spec_from_file_location(path.stem, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _scope():
    old = _plan(HISTORY / "plan-002/plan.json", SOURCE_PLAN_SHA)
    preceding = _read_bound(HISTORY / "native-codex-004/receipt.json", PRECEDING_RESULT_SHA)
    absence = _read_bound(HISTORY / "native-codex-004-owned-absence.json", PRECEDING_ABSENCE_SHA)
    if (preceding["plan_sha256"] != SOURCE_PLAN_SHA or preceding["provider"] != "codex"
            or preceding["status"] != "completed_codex_scope"
            or preceding["summary"]["decision"] != "retain_max1"
            or absence["controller_os_exit"] != 0 or absence["native_group_absence_recorded"] is not True
            or absence["native_receipt_sha256"] != PRECEDING_RESULT_SHA):
        raise ValueError("preceding Codex decision is not the pinned max1 retention")
    controls_path = HISTORY / "base-controls-002/receipt.json"
    controls = _load_controls(controls_path, CONTROLS_SHA, SOURCE_PLAN_SHA)
    reuse = _read_bound(controls_path, CONTROLS_SHA)["reuse"]
    first_plan = _read_bound(HISTORY / "plan-001/plan.json", reuse["plan_sha256"])
    first_controls_path = HISTORY / "base-controls-001/receipt.json"
    first_controls = _load_controls(first_controls_path, reuse["receipt_sha256"], reuse["plan_sha256"])
    cases = [row for row in old["cases"] if row["provider"] == "codex"]
    if (tuple(row["repo_id"] for row in cases) != REPOSITORIES
            or old["policies"]["max1"] != POLICIES["max1"]
            or old["policy_sha256s"]["max1"] != POLICY_SHA256["max1"]
            or old["models"]["codex"] != MODEL_SETTINGS["codex"]
            or (old["solver_seconds"], old["evaluation_seconds"]) != (SOLVER_SECONDS, TEST_SECONDS)):
        raise ValueError("fixed Codex scope or incumbent settings differ")
    bases = {}
    for case in cases:
        key = _base_key(case)
        base = controls[key]
        checks = base["checks"]
        source_path, source_pins = controls_path, old["source_pins"]
        if key in reuse["retained_bases"]:
            if first_controls[key] != base:
                raise ValueError("retained baseline differs from its first receipt")
            source_path, source_pins = first_controls_path, first_plan["source_pins"]
        if (base["repo_id"] != case["repo_id"] or base["task_id"] != case["task_id"]
                or checks["target"] is not False or checks["provider_called"] is not False
                or checks["adapter_sha256"] != source_pins["repo_checks.py"]
                or checks["commitments"]["supplied_candidate_sha256"] != base["base_tree_sha256"]
                or not checks["lifecycle"] or not all(value is True for value in checks["lifecycle"].values())
                or parse_json((source_path.parent / key / "result.json").read_bytes()) != checks):
            raise ValueError("unrepaired registered baseline lacks its original evidence")
        bases[case["case_id"]] = base
    return old, cases, bases


def _packet_evidence(policy, selection, question):
    exposure = {}
    for role, message in packets(policy, selection).items():
        raw = message.encode("utf-8")
        exposure[role] = {
            "sha256": _sha(raw), "bytes": len(raw),
            "stdin_sha256": _sha(_role_prompt(question, role, message).encode("utf-8")),
            "card_sha256s": [card.content_sha256 for card in selection.cards] if raw else [],
            "card_source_ids": [card.source_task_id for card in selection.cards] if raw else [],
        }
    return exposure


def _prepare(frozen=None):
    sources = _source_pins()
    old, old_cases, bases = _scope()
    load_extension(EXTENSION, EXTENSION_SHA256)
    encode = _codec()
    data = []
    incumbent = old["policies"]["max1"]
    for original in old_cases:
        spec, question, public = _case(original["repo_id"], original["task_id"])
        if any(original.get(name) != value for name, value in public.items()):
            raise ValueError("public question or source is outside the exact approved scope")
        bank, lineage = load_history(spec.repo_id, "codex", original["task_id"])
        if lineage != original["history"]:
            raise ValueError("historical card lineage differs")
        base_selection = select(incumbent, bank, question, encode)
        if _selection(base_selection) != original["selection"]["max1"]:
            raise ValueError("baseline selection differs from the authorized one-card input")
        data.append((original, spec, question, bank, base_selection))

    tried = {digest(incumbent), old["policy_sha256s"]["max2"]}
    proposals = [(case, question, bank) for case, _, question, bank, _ in data]
    proposal, selected, planning = choose_proposal(incumbent, proposals, encode, tried)
    candidate = proposal["policy"]
    changes = [name for name in incumbent if candidate[name] != incumbent[name]]
    if len(changes) != 1 or candidate["max_cards"] != incumbent["max_cards"] or candidate["max_cards"] != 1:
        raise ValueError("a different single rule and a one-card cap are required")
    why = (f"本地回放有 {planning['changed_pair_count']}/{len(data)} 道题的角色输入不同，"
           "达到候选中的最高覆盖，同分按提案器原有顺序选取。")
    if changes == ["application_protocol"] and candidate["application_protocol"] == "transferable-lesson-paths-v1":
        why += "用同一张卡检验更具体的路径验证指引能否改善后续修复。"
    proposal = {**proposal, "why": why}
    policies = {"incumbent": incumbent, "candidate": candidate}
    plan = {"schema": SCHEMA, "provider": "codex", "model": MODEL_SETTINGS["codex"],
            "source_plan_sha256": SOURCE_PLAN_SHA, "controls_sha256": CONTROLS_SHA,
            "preceding_result_sha256": PRECEDING_RESULT_SHA, "preceding_absence_sha256": PRECEDING_ABSENCE_SHA,
            "source_pins": sources,
            "source_runner_pins": old["source_pins"], "helper_pins": HELPERS,
            "solver_seconds": SOLVER_SECONDS, "evaluation_seconds": TEST_SECONDS,
            "proposal": proposal, "planning": planning, "policies": policies,
            "policy_sha256s": {arm: digest(policy) for arm, policy in policies.items()},
            "decision_metric": "repaired_target_on_verified_paired_exposure",
            "regression_decision_weight": "observation_only", "stop_on_confirmed_codex_credit": True,
            "previously_authorized_payload_only": True, "cases": []}
    inputs = {}
    for i, (original, spec, question, _, base_selection) in enumerate(data):
        case_id = original["case_id"]
        selections = {"incumbent": base_selection, "candidate": selected[case_id]}
        allowed = set(original["selection"]["max1"]["card_sha256s"]) | set(original["selection"]["max2"]["card_sha256s"])
        if any(len(result.cards) > 1 or not {card.content_sha256 for card in result.cards} <= allowed
               for result in selections.values()):
            raise ValueError("an outbound card falls outside the previous case-specific approval")
        exposure = {arm: _packet_evidence(policies[arm], selection, question)
                    for arm, selection in selections.items()}
        case = {name: original[name] for name in (
            "case_id", "repo_id", "provider", "task_id", "task_sha256", "public_bundle_sha256",
            "repository_revision", "position",
        )}
        case.update(exposure=exposure, selection={a: _selection(s) for a, s in selections.items()},
                    base_tree_sha256=bases[case_id]["base_tree_sha256"],
                    approved_card_sha256s=sorted(allowed),
                    arm_order=list(ARMS if i % 2 == 0 else reversed(ARMS)))
        plan["cases"].append(case)
        inputs[case_id] = (spec, question, selections)
    if frozen is not None and frozen != plan:
        raise ValueError("prepared plan differs from the frozen round")
    return plan, inputs, bases


def _check_sources(plan):
    if _source_pins() != plan["source_pins"]:
        raise ValueError("round source changed")
    _plan(HISTORY / "plan-002/plan.json", SOURCE_PLAN_SHA)


def _arm(plan, case, spec, question, arm, selection, baseline, directory, run_role):
    directory.mkdir()
    expected = case["exposure"][arm]
    policy = plan["policies"][arm]
    if _packet_evidence(policy, selection, question) != expected:
        raise ValueError("runtime role packets differ from the frozen inputs")
    identity = {"case_id": case["case_id"], "arm": arm, "base_tree_sha256": case["base_tree_sha256"],
                "policy_sha256": plan["policy_sha256s"][arm], "exposure": expected}
    _write(directory / "request.json", identity)
    roles, checks, candidate_sha = [], None, None
    with tempfile.TemporaryDirectory(prefix="rsi-codex-rule-solver-") as temp:
        workspace = Path(temp) / "repository"
        if _checkout(spec, case["task_id"], workspace) != case["base_tree_sha256"]:
            raise ValueError("solver starting tree differs from the prior controlled baseline")
        memory = packets(policy, selection)
        started = time.monotonic()
        for role in ROLES:
            remaining = SOLVER_SECONDS - (time.monotonic() - started)
            if remaining <= 0:
                break
            cap = SOLVER_SECONDS - REVIEW_RESERVE_SECONDS if role == "implementation" else SOLVER_SECONDS
            terminal = run_role("codex", workspace, question, role, memory[role], min(remaining, cap))
            roles.append(terminal)
            _write(directory / f"{role}.json", terminal)
            if (terminal["provider"], terminal["role"], terminal["model"], terminal["effort"]) != (
                "codex", role, MODEL_SETTINGS["codex"]["model"], MODEL_SETTINGS["codex"]["effort"],
            ):
                raise ValueError("native role identity differs")
            if (terminal.get("stdin_sha256") != expected[role]["stdin_sha256"]
                    or terminal.get("memory_sha256") != expected[role]["sha256"]):
                raise ValueError("native role input lineage differs")
            if terminal["stop_cause"] is not None or not all(terminal.get(key) is True for key in (
                "completed", "stdin_submitted", "owned_process_group_absent",
            )):
                break
        if len(roles) == len(ROLES) and all(terminal["stop_cause"] is None and all(
            terminal[key] is True for key in ("completed", "stdin_submitted", "owned_process_group_absent")
        ) for terminal in roles):
            candidate_sha = _tree(spec, workspace)
            checks = _checks(spec, case, workspace, directory / "evaluation")
            if (_tree(spec, workspace) != candidate_sha
                    or checks["adapter_sha256"] != plan["source_runner_pins"]["repo_checks.py"]):
                raise ValueError("official evaluator or scored tree changed")
            if checks["target"] is not None:
                commitments = {**baseline["commitments"], "supplied_candidate_sha256": candidate_sha}
                if (checks["commitments"] != commitments or checks["provider_called"] is not False
                        or not all(value is True for value in checks["lifecycle"].values())):
                    raise ValueError("actual evaluation commitments differ from the registered baseline")
    result = {**identity, "roles": roles, "checks": checks, "candidate_tree_sha256": candidate_sha}
    _write(directory / "result.json", result)
    return result


def run(plan_path, plan_sha, output):
    plan, inputs, bases = _prepare(_read_bound(plan_path, plan_sha))
    observer = _helper("credit_role_v3.py")
    deadlines = _helper("continue-003.py")
    output = _new_output(output)
    _write(output / "request.json", {"plan_sha256": plan_sha, "provider": "codex", "os_pid": os.getpid()})
    results, budget_unknown = [], []
    current = None
    status = "completed"
    error = None
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _interrupted)
    try:
        for case in plan["cases"]:
            case_id = case["case_id"]
            spec, question, selections = inputs[case_id]
            pair = output / case["repo_id"]
            pair.mkdir()
            for arm in case["arm_order"]:
                _check_sources(plan)
                current = {"case_id": case_id, "arm": arm}
                result = _arm(plan, case, spec, question, arm, selections[arm], bases[case_id]["checks"],
                              pair / arm, observer.run_role)
                results.append(result)
                current = None
                _check_sources(plan)
                if any(role["stop_cause"] == "provider_credit_exhausted" for role in result["roles"]):
                    status = "stopped_credit_exhausted"
                    break
                if result["checks"] is None or result["checks"]["target"] is None:
                    if deadlines._clean_deadline(result) and all(
                        role["credit_observation"] == "not_observed"
                        and role["credit_terminal_error_count"] == role["provider_error_envelope_count"] == 0
                        for role in result["roles"]
                    ):
                        budget_unknown.append({"case_id": case_id, "arm": arm})
                    else:
                        status = "stopped_unscored_evidence"
                        break
            if status != "completed":
                break
    except (Exception, SystemExit) as exc:
        status, error = "stopped_execution_exception", type(exc).__name__
        print(f"{error} while processing {current}", file=sys.stderr)
    finally:
        for process in tuple(_ACTIVE_PROCESSES):
            _kill_owned(process)
    summary = summarize(plan["cases"], {key: base["checks"] for key, base in bases.items()}, results, status=status)
    registered_unclosed = None
    if current is not None and (pair / current["arm"] / "request.json").is_file():
        registered_unclosed = current
    receipt = {"schema": SCHEMA, "plan_sha256": plan_sha, "status": status, "provider": "codex",
               "results": results, "budget_unknown": budget_unknown, "error_type": error,
               "registered_unclosed_arm": registered_unclosed, "summary": summary}
    _write(output / "receipt.json", receipt)
    return {"status": status, "attempted": len(results), "decision": summary["decision"],
            "receipt_sha256": _sha((output / "receipt.json").read_bytes())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "check", "run", "report"))
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-sha256")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--receipt-sha256")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.action == "plan":
        plan, _, _ = _prepare()
        output = _new_output(args.output) / "plan.json"
        _write(output, plan)
        planning = plan["planning"]
        result = {"plan_sha256": _sha(output.read_bytes()), "changes": plan["proposal"]["changes"],
                  "changed_pair_count": planning["changed_pair_count"], "counts": planning["candidate_counts"]}
    elif args.action == "check":
        plan, _, _ = _prepare(_read_bound(args.plan, args.plan_sha256))
        result = {"matches": True, "cases": len(plan["cases"]), "provider_called": False}
    elif args.action == "run":
        result = run(args.plan, args.plan_sha256, args.output)
    else:
        plan = _read_bound(args.plan, args.plan_sha256)
        receipt = _read_bound(args.receipt, args.receipt_sha256)
        if receipt["plan_sha256"] != args.plan_sha256:
            raise ValueError("receipt belongs to a different round")
        _check_sources(plan)
        _, _, bases = _scope()
        for row in receipt["results"]:
            repo = row["case_id"].split("/", 1)[0]
            detail = args.receipt.parent / repo / row["arm"] / "result.json"
            if parse_json(detail.read_bytes()) != row:
                raise ValueError("an arm result differs from its terminal receipt")
        independent = summarize(plan["cases"], {key: base["checks"] for key, base in bases.items()},
                                receipt["results"], status=receipt["status"])
        if independent != receipt["summary"]:
            raise ValueError("the displayed decision differs from the terminal receipt")
        paths = render(_new_output(args.output), plan, receipt)
        result = {**{name: str(path) for name, path in paths.items()}, "decision": independent["decision"]}
    print(canonical(result))
    return int(args.action == "run" and result["status"] != "completed")


if __name__ == "__main__":
    raise SystemExit(main())
