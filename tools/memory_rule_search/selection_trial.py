"""Plan and execute one Codex card-selection contrast on the sealed nine-repo scope."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
import os
from pathlib import Path
import signal

from . import repo_pair
from .loop import canonical, digest
from .policy import validate_policy
from .repo_eval import ROOT, SOLVER_SECONDS, TEST_SECONDS, _case, _codec
from .repo_matrix import EXTENSION, EXTENSION_SHA256, _selection, load_extension
from .repo_matrix_history import load_history
from .repo_matrix_solvers import MODEL_SETTINGS
from .native_eval import _ACTIVE_PROCESSES, _interrupted, _kill_owned, _sha, _write
from .repo_pair_results import summarize
from .selection_rules import BASE_RULE, candidates, select


PREVIOUS = ROOT / "artifacts/memory-rule-search/max1-rule-nine-repos-20261121-001"
PREVIOUS_PLAN_SHA = "7c9912bc77a78dd9279878c5aa16a551323710c3bd6f8f844eddd8ee9801cabe"
PREVIOUS_RECEIPT_SHA = "b184fc1f558a868ef1e0c3c4ae54b4165e5e64854f3d9a57ffda66d47b6d2fcd"
PREVIOUS_ABSENCE_SHA = "6daf216b66c60b07f72c2f90ce7808911e51b08057c804ec2e27bd0700c4afb9"
ARMS = repo_pair.ARMS


@dataclass(frozen=True)
class Case:
    original: dict
    spec: object
    question: str
    bank: tuple
    approved: frozenset[str]


@dataclass
class Scope:
    initial_rule: dict
    cases: tuple[Case, ...]
    bases: dict
    source_runner_pins: dict
    encode: object
    last_diagnostics: dict = field(default_factory=dict)


def _pins():
    return {**repo_pair._source_pins(), **{
        name: _sha(Path(__file__).with_name(name).read_bytes())
        for name in ("selection_trial.py", "selection_rules.py", "repo_pair_absence.py")
    }}


def scope():
    old, original, bases = repo_pair._scope()
    plan = repo_pair._read_bound(PREVIOUS / "round-001-plan/plan.json", PREVIOUS_PLAN_SHA)
    receipt = repo_pair._read_bound(PREVIOUS / "round-001-native/receipt.json", PREVIOUS_RECEIPT_SHA)
    absence = repo_pair._read_bound(PREVIOUS / "round-001-owned-absence.json", PREVIOUS_ABSENCE_SHA)
    if (plan["policies"]["incumbent"] != BASE_RULE or old["policies"]["max1"] != BASE_RULE
            or receipt["plan_sha256"] != PREVIOUS_PLAN_SHA or receipt["status"] != "completed"
            or receipt["summary"]["decision"] != "inconclusive"
            or absence["native_receipt_sha256"] != PREVIOUS_RECEIPT_SHA
            or absence["closure_status"] != "observed" or absence["controller_os_exit"] != 0):
        raise ValueError("prior round does not establish the original one-card baseline")
    repo_pair._check_sources(plan)
    load_extension(EXTENSION, EXTENSION_SHA256)
    encode = _codec()
    cases = []
    for row in original:
        spec, question, public = _case(row["repo_id"], row["task_id"])
        if any(row.get(name) != value for name, value in public.items()):
            raise ValueError("public task or source differs from the authorized plan")
        bank, provenance = load_history(spec.repo_id, "codex", row["task_id"])
        if provenance != row["history"] or _selection(select(BASE_RULE, bank, question, encode)) != row["selection"]["max1"]:
            raise ValueError("history or original selection differs")
        approved = frozenset(row["selection"]["max1"]["card_sha256s"] + row["selection"]["max2"]["card_sha256s"])
        cases.append(Case(row, spec, question, bank, approved))
    return Scope(BASE_RULE.copy(), tuple(cases), bases, old["source_pins"], encode)


def _card_profile(chosen):
    return [selected.cards[0].content_sha256 if len(selected.cards) == 1 and selected.body else None
            for selected in chosen]


def _is_allowed(cases, profile):
    return all(sha in case.approved for case, sha in zip(cases, profile, strict=True))


def _pick(context, rule):
    return [select(rule, case.bank, case.question, context.encode) for case in context.cases]


def propose_round(context, incumbent, tried_exposures, round_number):
    """Prefer a simple authorized rule with a distinct true card substitution."""
    incumbent = validate_policy(incumbent)
    tried = set(tried_exposures)
    chosen = _pick(context, incumbent)
    before = _card_profile(chosen)
    if not _is_allowed(context.cases, before):
        raise ValueError("incumbent must send exactly one authorized card on each case")
    counts = Counter()
    ranked = []
    for index, proposal in enumerate(candidates(incumbent)):
        counts["proposed"] += 1
        rule = proposal["rule"]
        selected = _pick(context, rule)
        after = _card_profile(selected)
        if None in after:
            counts["missing_card"] += 1
            continue
        if not _is_allowed(context.cases, after):
            counts["outside_approved_scope"] += 1
            continue
        changed = [case.original["repo_id"] for case, left, right in zip(context.cases, before, after, strict=True)
                   if left != right]
        if not changed:
            counts["same_cards"] += 1
            continue
        contrast = digest(sorted((before, after)))
        if contrast in tried:
            counts["already_tested"] += 1
            continue
        ranked.append((len(proposal["changes"]), -len(changed), index, contrast, proposal, selected, changed))
    context.last_diagnostics = {**counts, "eligible_distinct_contrasts": len({entry[3] for entry in ranked})}
    if not ranked:
        return None
    _, _, _, contrast, proposal, selected, changed = min(ranked, key=lambda row: row[:3])
    rule = proposal["rule"]
    policies = {"incumbent": incumbent, "candidate": rule}
    reason = (f"{proposal['why'].rstrip('。')}。冻结回放中有 {len(changed)}/9 对实际换卡"
              f"（{'、'.join(changed)}）。候选按改动字段数、换卡覆盖数、原提案顺序排序。")
    plan = {"schema": repo_pair.SCHEMA, "provider": "codex", "model": MODEL_SETTINGS["codex"],
            "source_plan_sha256": repo_pair.SOURCE_PLAN_SHA, "controls_sha256": repo_pair.CONTROLS_SHA,
            "preceding_result_sha256": PREVIOUS_RECEIPT_SHA, "preceding_absence_sha256": PREVIOUS_ABSENCE_SHA,
            "source_pins": _pins(), "source_runner_pins": context.source_runner_pins,
            "helper_pins": repo_pair.HELPERS, "solver_seconds": SOLVER_SECONDS, "evaluation_seconds": TEST_SECONDS,
            "incumbent_rule": incumbent, "candidate_rule": rule, "policies": policies,
            "policy_sha256s": {arm: digest(policy) for arm, policy in policies.items()},
            "proposal": {"changes": proposal["changes"], "why": reason},
            "planning": {**context.last_diagnostics, "changed_repositories": changed, "card_swaps": []},
            "round_number": round_number, "prior_exposures": sorted(tried), "exposure_contrast_sha256": contrast,
            "decision_metric": "repaired_target_on_verified_card_substitution",
            "regression_decision_weight": "observation_only", "stop_on_confirmed_codex_credit": True,
            "previously_authorized_payload_only": True, "cases": []}
    inputs = {}
    for index, (case, left, right) in enumerate(zip(context.cases, chosen, selected, strict=True)):
        original = case.original
        selections = {"incumbent": left, "candidate": right}
        row = {name: original[name] for name in (
            "case_id", "repo_id", "provider", "task_id", "task_sha256", "public_bundle_sha256",
            "repository_revision", "position",
        )}
        row.update(exposure={arm: repo_pair._packet_evidence(policies[arm], choice, case.question)
                             for arm, choice in selections.items()},
                   selection={arm: _selection(choice) for arm, choice in selections.items()},
                   base_tree_sha256=context.bases[row["case_id"]]["base_tree_sha256"],
                   approved_card_sha256s=sorted(case.approved),
                   arm_order=list(ARMS if (index + round_number) % 2 else reversed(ARMS)))
        plan["cases"].append(row)
        inputs[row["case_id"]] = case, selections
        if row["repo_id"] in changed:
            match = {}
            for arm, choice in selections.items():
                card = choice.cards[0]
                match[arm] = {"source_task_id": card.source_task_id,
                              "overlap": choice.evidence["match_counts"][card.memory_id]}
            plan["planning"]["card_swaps"].append({"repo_id": row["repo_id"], **match})
            if proposal["changes"] == [{"field": "scope_rerank", "from": "none", "to": "surface"}]:
                old, new = match["incumbent"], match["candidate"]
                plan["proposal"]["why"] += (
                    f" {row['repo_id']} 从 {old['source_task_id']} 换成 {new['source_task_id']}，"
                    f"影响范围重叠词项从 {old['overlap']['surface']} 增至 {new['overlap']['surface']}。"
                )
    return plan, inputs


def _check_sources(plan):
    if _pins() != plan["source_pins"]:
        raise ValueError("selection round source changed")
    repo_pair._plan(repo_pair.HISTORY / "plan-002/plan.json", repo_pair.SOURCE_PLAN_SHA)


def _unscored_status(result, deadlines):
    roles = result["roles"]
    if any(role["stop_cause"] == "provider_credit_exhausted" for role in roles):
        return "stopped_credit_exhausted"
    if result["checks"] is not None and result["checks"]["target"] is not None:
        return None
    if deadlines._clean_deadline(result) and all(
        role["credit_observation"] == "not_observed"
        and role["credit_terminal_error_count"] == role["provider_error_envelope_count"] == 0 for role in roles
    ):
        return "budget_unknown"
    return "stopped_unscored_evidence"


def run(plan_path, plan_sha, output):
    frozen = repo_pair._read_bound(plan_path, plan_sha)
    context = scope()
    prepared = propose_round(context, frozen["incumbent_rule"], frozen["prior_exposures"], frozen["round_number"])
    if prepared is None:
        raise ValueError("frozen contrast no longer qualifies")
    plan, inputs = prepared
    if plan != {key: value for key, value in frozen.items()
                if key not in ("campaign_sha256", "prior_round_close_sha256")}:
        raise ValueError("frozen selection plan or authorization scope differs")
    output = repo_pair._new_output(output)
    _write(output / "request.json", {"plan_sha256": plan_sha, "provider": "codex", "os_pid": os.getpid()})
    observer = repo_pair._helper("credit_role_v3.py")
    deadlines = repo_pair._helper("continue-003.py")
    status = "completed"
    error, unclosed, directory = None, None, None
    results, budget = [], []
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _interrupted)
    try:
        for row in plan["cases"]:
            case_id = row["case_id"]
            case, selections = inputs[case_id]
            pair_dir = output / row["repo_id"]
            pair_dir.mkdir()
            for arm in row["arm_order"]:
                _check_sources(plan)
                unclosed = {"case_id": case_id, "arm": arm}
                directory = pair_dir / arm
                result = repo_pair._arm(plan, row, case.spec, case.question, arm, selections[arm],
                                        context.bases[case_id]["checks"], directory, observer.run_role)
                results.append(result)
                stop = _unscored_status(result, deadlines)
                if stop == "budget_unknown":
                    budget.append(unclosed)
                unclosed = None
                if stop and stop != "budget_unknown":
                    status = stop
                    break
                _check_sources(plan)
            if status != "completed":
                break
    except (Exception, SystemExit) as exc:
        status, error = "stopped_execution_exception", type(exc).__name__
    finally:
        for process in tuple(_ACTIVE_PROCESSES):
            _kill_owned(process)
    if directory is None or not (directory / "request.json").is_file():
        unclosed = None
    summary = summarize(plan["cases"], {key: value["checks"] for key, value in context.bases.items()},
                        results, status=status)
    _write(output / "receipt.json", {"schema": repo_pair.SCHEMA, "plan_sha256": plan_sha, "status": status,
                                     "provider": "codex", "results": results, "budget_unknown": budget,
                                     "registered_unclosed_arm": unclosed, "error_type": error, "summary": summary})
    print(canonical({"status": status, "round": plan["round_number"], "attempted": len(results),
                     "decision": summary["decision"]}))
    return int(status != "completed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run",))
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    raise SystemExit(run(args.plan, args.plan_sha256, args.output))
