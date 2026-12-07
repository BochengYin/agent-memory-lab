"""Frozen, serial Codex RSI with real repository T and original-card ablations."""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import tempfile

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import render_lessons_prompt
from tools.memory_rule_search import repo_matrix, repo_pair, repo_pair_absence, selection_trial
from tools.memory_rule_search.loop import canonical, digest
from tools.memory_rule_search.native_eval import _ACTIVE_PROCESSES, _interrupted, _kill_owned, _sha, _write
from tools.memory_rule_search.policy import BASE_POLICY, Selection
from tools.memory_rule_search.repo_eval import ROOT, SOLVER_SECONDS, TEST_SECONDS, _case, _codec
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS

from . import mechanism_native_inventory as inventory
from . import nine_repo_sequence as online
from .external_history_run import _lock
from .mechanism_confirmation import make_request, decide
from .mechanism_rsi import MechanismPolicy
from .retrieval import retrieve
from .v2 import from_card

SCHEMA = "personal-memory/native-rsi/v1"
GUARD = ROOT / "artifacts/memory-rule-search/external-history-dispatch-guard"
PACKET_POLICY = {**BASE_POLICY, "max_cards": 2, "role_delivery": "both"}
AXES = (
    ("require_transfer_contract", "逐字绑定原卡规则与当前行为，核查范围和排除条件，拒绝相邻主题。"),
    ("prioritize_references", "优先召回公开题面明确引用的前题原卡，再验证适用性。"),
    ("prioritize_conditions", "优先匹配原卡的适用条件，检验是否减少主题词挤占。"),
    ("weight_rare_terms", "降低卡库共有词的影响，突出具体接口与行为术语。"),
)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _read(path):
    return repo_pair_absence._metadata(Path(path))


def _progress(root, **fields):
    value = {"schema": SCHEMA, "updated_at_utc": _now(), **fields}
    temporary = root / "progress.tmp"
    temporary.write_text(canonical(value) + "\n", encoding="utf-8")
    temporary.replace(root / "progress.json")
    print(canonical(value), flush=True)


def pins():
    local = ("mechanism_native.py", "mechanism_native_inventory.py", "mechanism_native_verify.py",
             "mechanism_assessor_wire.py",
             "mechanism_confirmation.py", "mechanism_rsi.py", "sequence_roles.py")
    return {**online._pins(), **inventory.pins(),
            **{str(Path(__file__).with_name(name).relative_to(ROOT)):
               _sha(Path(__file__).with_name(name).read_bytes()) for name in local}}


def _assert_pins(plan):
    if pins() != plan["source_pins"]:
        raise ValueError("campaign source or immutable public inputs changed")
    for path, pin in plan.get("control_result_pins", {}).items():
        if _sha((ROOT / path).read_bytes()) != pin:
            raise ValueError("fresh untouched baseline evidence changed")


def prepare(output):
    """Fresh provider-free untouched controls; original card sources remain sealed."""
    output = repo_pair._new_output(Path(output))
    authorization = output.parent / "authorization.json"
    authority = _read(authorization)
    if authority.get("provider") != "codex" or authority.get("round_limit") != 10:
        raise ValueError("the concrete Codex ten-round user authorization is required")
    _write(output / "request.json", {"schema": SCHEMA, "phase": "provider_free_prepare",
                                     "os_pid": os.getpid(), "started_at_utc": _now()})
    source_pins = pins()
    repo_matrix.load_extension(repo_matrix.EXTENSION, repo_matrix.EXTENSION_SHA256)
    cases = inventory.load_cases()
    controls = {}
    for case in cases:
        row = case["meta"]
        key = row["repo_id"] + "-" + row["task_id"]
        _progress(output, phase="fresh_unrepaired_control", case_id=row["case_id"], provider_calls=0)
        spec, text, metadata = _case(row["repo_id"], row["task_id"])
        if text != case["question"] or any(row[k] != v for k, v in metadata.items()):
            raise ValueError("current public case differs from admitted-source inventory")
        with tempfile.TemporaryDirectory(prefix="rsi-native-control-") as temp:
            workspace = Path(temp) / "repository"
            tree = repo_matrix._checkout(spec, row["task_id"], workspace)
            checks = repo_matrix._checks(spec, row, workspace, output / key)
            if repo_matrix._tree(spec, workspace) != tree:
                raise ValueError("untouched control changed during formal evaluation")
        absence = online._evaluator_absence(checks)
        if (checks["target"] is not False or checks["provider_called"] is not False
                or not checks["lifecycle"] or not all(v is True for v in checks["lifecycle"].values())
                or absence["status"] not in ("absent", "no_journaled_names")
                or checks["commitments"]["supplied_candidate_sha256"] != tree):
            raise ValueError("fresh original T or formal evaluation closure is not established")
        controls[row["case_id"]] = {"base_tree_sha256": tree, "checks": checks,
                                    "absence": absence,
                                    "evaluation_receipt_sha256": _sha((output / key / "result.json").read_bytes())}
        if pins() != source_pins:
            raise ValueError("source changed during fresh controls")
        _progress(output, phase="control_closed", case_id=row["case_id"], target=False,
                  regression=checks["regression"], exact_owned_absence=True)
    plan = {"schema": SCHEMA, "provider": "codex", "model": MODEL_SETTINGS["codex"],
            "authorization_path": str(authorization.relative_to(ROOT)),
            "authorization_sha256": _sha(authorization.read_bytes()),
            "round_limit": 10, "initial_policy": asdict(MechanismPolicy()),
            "solver_seconds": SOLVER_SECONDS, "evaluation_seconds": TEST_SECONDS,
            "source_pins": source_pins, "source_runner_pins": repo_matrix._source_pins(),
            "packet_policy": PACKET_POLICY, "cases": [c["meta"] for c in cases],
            "card_provenance": {c["meta"]["case_id"]: c["provenance"] for c in cases},
            "controls": controls, "source_cards": "actual_earlier_original_writebacks_unchanged",
            "control_result_pins": {str((output / (c["meta"]["repo_id"] + "-" + c["meta"]["task_id"]) /
                                          "result.json").relative_to(ROOT)):
                                    controls[c["meta"]["case_id"]]["evaluation_receipt_sha256"] for c in cases},
            "adoption": "candidate_vs_incumbent_repaired_T_at_least_one_gain_zero_reverse",
            "regression": "observation_only", "credit_stop": "global_on_confirmed_credit_exhaustion",
            "genericity_scope": "finite_rule_space_on_inspected_real_repository_cohort_not_blind_generalization"}
    _write(output / "plan.json", plan)
    _write(output / "closed.json", {"schema": SCHEMA, "status": "prepared", "provider_calls": 0,
                                    "plan_sha256": _sha((output / "plan.json").read_bytes())})
    _progress(output, phase="prepared", cases=len(cases), provider_calls=0)
    return plan


def proposals(incumbent, tried, prior_selection):
    for name, reason in AXES:
        if name == "require_transfer_contract":
            if incumbent.require_transfer_contract:
                continue
            policy = replace(incumbent, require_transfer_contract=True)
        else:
            if getattr(incumbent.recall, name):
                continue
            policy = replace(incumbent, recall=replace(incumbent.recall, **{name: True}))
        if digest(asdict(policy)) not in tried:
            yield name, policy, reason
    if any(row["bank_count"] > incumbent.candidate_limit for row in prior_selection):
        policy = replace(incumbent, candidate_limit=min(32, incumbent.candidate_limit * 2))
        if policy != incumbent and digest(asdict(policy)) not in tried:
            yield "candidate_limit", policy, "卡库超过现行召回窗口，检验扩大窗口能否找到可迁移的原卡。"
    if any(any(a["status"] == "delivery_limit" for a in row["audit"]) for row in prior_selection):
        policy = replace(incumbent, delivery_limit=min(2, incumbent.delivery_limit + 1))
        if policy != incumbent and digest(asdict(policy)) not in tried:
            yield "delivery_limit", policy, "第二张原卡已经通过适用性判断，检验增加一张能否提高 T。"


def refreeze(previous_path, previous_sha, failure_path, output):
    """Version a transport-only fix after a proven zero-coding stop.

    Retain the actual fresh untouched controls when their evaluator, data and
    source bytes are unchanged. This does not rerun a started coding arm.
    """
    previous_path = repo_pair_absence._ordinary_path(previous_path)
    failure_path = repo_pair_absence._ordinary_path(failure_path)
    if _sha(previous_path.read_bytes()) != previous_sha:
        raise ValueError("prior frozen plan hash differs")
    previous, failure = _read(previous_path), _read(failure_path)
    if (failure.get("coding_attempts") != 0 or failure.get("controller_os_exit") != 1
            or failure.get("awake_os_exit") != 0 or failure.get("independent_pid_query_empty") is not True):
        raise ValueError("transport correction requires a closed zero-coding attempt")
    actual = pins()
    changed = {key for key in previous["source_pins"] if previous["source_pins"][key] != actual.get(key)}
    added = actual.keys() - previous["source_pins"].keys()
    allowed = {"tools/personal_memory/mechanism_native.py", "tools/personal_memory/mechanism_assessor_wire.py"}
    if not (changed | added) <= allowed or previous["source_runner_pins"] != repo_matrix._source_pins():
        raise ValueError("only the new assessor transport/controller may change, never the evaluator or data")
    for path, pin in previous["control_result_pins"].items():
        if _sha((ROOT / path).read_bytes()) != pin:
            raise ValueError("original fresh control artifact changed")
    if _sha((ROOT / failure["source_archive"]).read_bytes()) != previous["source_pins"]["tools/personal_memory/mechanism_native.py"]:
        raise ValueError("original failed controller source is not preserved exactly")
    output = repo_pair._new_output(Path(output))
    plan = {**previous, "source_pins": actual,
            "assessor_wire": "exact_context_bound_short_aliases/v1",
            "transport_correction": {"previous_plan": str(previous_path.relative_to(ROOT)),
                                     "previous_plan_sha256": previous_sha,
                                     "failure_closure": str(failure_path.relative_to(ROOT)),
                                     "failure_closure_sha256": _sha(failure_path.read_bytes()),
                                     "source_changes": sorted(changed | added),
                                     "fresh_controls_reused_without_rerun": True,
                                     "coding_started_in_prior_attempt": 0}}
    _write(output / "plan.json", plan)
    _write(output / "closed.json", {"status": "metadata_refrozen", "provider_calls": 0, "docker_calls": 0,
                                    "plan_sha256": _sha((output / "plan.json").read_bytes())})
    return plan


class NativeStop(Exception):
    pass


def _credit(root, terminal, *, raise_stop=True):
    if (terminal.get("stop_cause") == "provider_credit_exhausted"
            or terminal.get("credit_observation") == "confirmed"):
        path = root / "credit-stop.json"
        if not path.exists():
            _write(path, {"schema": SCHEMA, "at_utc": _now(), "native_terminal": terminal})
        shared = GUARD / "credit-stop.json"
        if not shared.exists():
            _write(shared, {"schema": SCHEMA, "campaign": str(root.relative_to(ROOT)),
                            "reason": "provider_credit_exhausted", "observed_at_utc": _now()})
        if raise_stop:
            raise NativeStop("stopped_credit_exhausted")
        return True
    return False


def _select(case, policy, directory, cache, root):
    from .sequence_roles import judge
    from .mechanism_assessor_wire import AliasRequest

    records = {from_card(card, case["meta"]["repo_id"], "repository"): card for card in case["bank"]}
    by_id = {record.memory_id: card for record, card in records.items()}
    context = online._context(case["meta"], case["question"])
    request = policy.request(records, context)
    key = request.request_sha256
    if key not in cache:
        out = root / "assessments" / key
        out.mkdir(parents=True, exist_ok=False)
        _write(out / "request.json", request.judge_input())
        if not request.candidates:
            cache[key] = None
        else:
            wire = AliasRequest(request)
            _write(out / "request-wire.json", wire.judge_input())
            _write(out / "wire-binding.json", wire.binding())
            _progress(root, phase="applicability", case_id=case["meta"]["case_id"],
                      assessment_request_sha256=key, transfer_contract=policy.require_transfer_contract)
            with tempfile.TemporaryDirectory(prefix="rsi-native-judge-") as temp:
                batch, terminal = judge(wire, Path(temp))
            _write(out / "terminal.json", terminal)
            _credit(root, terminal)
            if (not terminal["completed"] or not terminal["owned_process_group_absent"]
                    or batch is None or terminal["response_status"] != "json_object"):
                raise NativeStop("stopped_applicability_execution_or_response")
            _write(out / "assessment-wire.json", batch)
            batch = wire.normalize(batch)
            _write(out / "assessment.json", batch)
            cache[key] = batch
    result = retrieve(request, cache[key], limit=policy.delivery_limit)
    cards = tuple(by_id[row["memory_id"]] for row in result["selected"])
    body = render_lessons_prompt(cards, case["question"]) if cards else ""
    if len(_codec()(body)) > PACKET_POLICY["proxy_token_budget"]:
        raise NativeStop("stopped_render_budget_evidence")
    selection = Selection(cards, body)
    trace = {"request_sha256": key, "policy": asdict(policy), "bank_count": len(case["bank"]),
             "ranked": [online._card_metadata(by_id[row.record.memory_id]) for row in request.candidates],
             "selected": [online._card_metadata(card) for card in cards], "audit": result["audit"],
             "body_sha256": _sha(body.encode())}
    _write(directory, trace)
    return selection, trace


def _stats(pairs):
    result = {"gain": 0, "reverse": 0, "tie": 0, "unknown": 0}
    for before, after in pairs:
        key = ("unknown" if before is None or after is None else "gain" if not before and after
               else "reverse" if before and not after else "tie")
        result[key] += 1
    return result


def target_decision(pairs):
    stats = _stats(pairs)
    decision = ("inconclusive" if stats["unknown"] else "adopt" if stats["gain"] and not stats["reverse"]
                else "retain")
    return {"decision": decision, **stats}


def _confirmation(before_policy, after_policy, pairs, model):
    """Adapt independently audited native artifacts to the strict T-only interface."""
    cases, native = [], {}
    for case, before, after in pairs:
        row = case["meta"]
        context = online._context(row, case["question"])
        cases.append({"case_id": row["case_id"], "context": {**asdict(context), "evidence": [asdict(e) for e in context.evidence]},
                      "base_tree_sha256": before["base_tree_sha256"], "model": model["model"],
                      "effort": model["effort"], "budget_seconds": SOLVER_SECONDS,
                      "source_bank": [{"memory_id": card.memory_id, "content_sha256": card.content_sha256}
                                      for card in case["bank"]],
                      "packets": {"before": before["packet"], "after": after["packet"]}})
        native[row["case_id"]] = {"before": before, "after": after}
    if not cases:
        return {"decision": "retain", "reason": "no_distinct_rule_packet", "target": None}
    request = make_request(before_policy, after_policy, cases)
    runs = []
    for case in request["cases"]:
        for side in ("before", "after"):
            audited = native[case["case_id"]][side]
            runs.append({"case_id": case["case_id"], "side": side, "run_id": audited["run_id"],
                         "binding_sha256": case["binding_sha256"], "policy_sha256": request["policy_sha256"][side],
                         "closed": True, "owned_absence_verified": True, "credit_stop": False,
                         "target": audited["target"], "regression": audited["regression"],
                         **{key: audited[key] for key in ("closure_receipt_sha256", "cleanup_receipt_sha256",
                                                        "evaluation_receipt_sha256")},
                         "roles": {role: {"packet": audited["packet"],
                                          "receipt_sha256": audited["roles"][role]["receipt_sha256"]}
                                   for role in repo_pair.ROLES}})
    result = {"request_sha256": request["request_sha256"], "credit_stop": False, "runs": runs}

    def verified(frozen_request, frozen_result):
        if frozen_request != request or frozen_result != result:
            return False
        return all(audit["status"] == "scored" and all(
            _sha(Path(path).read_bytes()) == pin for path, pin in audit["evidence_pins"].items())
                   for by_side in native.values() for audit in by_side.values())

    return {"request": request, "result": result, **decide(request, result, verify_receipts=verified)}


def _enrich_audit(audited, directory):
    audited = {**audited, "run_id": str(directory.relative_to(ROOT)) + ":" + audited["request_sha256"]}
    actual_packets = [role["packet"] for role in audited["roles"].values()]
    if audited["status"] == "scored":
        if len(actual_packets) != 2 or actual_packets[0] != actual_packets[1]:
            raise ValueError("implementation and review did not receive the same actual original-card packet")
        audited["packet"] = actual_packets[0]
    files = [directory / name for name in ("request.json", "result.json", "implementation.json", "review.json")]
    files += [directory / "evaluation" / name for name in ("request.json", "result.json")]
    audited["evidence_pins"] = {str(path): _sha(path.read_bytes()) for path in files if path.is_file()}
    checks = {"request.json": audited["request_sha256"], "result.json": audited["result_sha256"]}
    checks.update({f"{role}.json": data["receipt_sha256"] for role, data in audited["roles"].items()})
    if audited["evaluation_receipt_sha256"] is not None:
        checks["evaluation/result.json"] = audited["evaluation_receipt_sha256"]
        checks["evaluation/request.json"] = audited["evaluation_request_sha256"]
    if any(audited["evidence_pins"].get(str(directory / name)) != pin for name, pin in checks.items()):
        raise ValueError("raw native evidence changed after independent arm audit")
    return audited


def run(plan_path, expected_sha, output):
    from .mechanism_native_verify import audit_arm

    plan_path = Path(plan_path)
    if _sha(plan_path.read_bytes()) != expected_sha:
        raise ValueError("frozen native campaign plan hash differs")
    plan = _read(plan_path)
    if _sha((ROOT / plan["authorization_path"]).read_bytes()) != plan["authorization_sha256"]:
        raise ValueError("concrete user authorization changed")
    _assert_pins(plan)
    repo_matrix.load_extension(repo_matrix.EXTENSION, repo_matrix.EXTENSION_SHA256)
    root = repo_pair._new_output(Path(output))
    _write(root / "request.json", {"schema": SCHEMA, "plan_sha256": expected_sha,
                                  "os_pid": os.getpid(), "started_at_utc": _now()})
    with _lock(GUARD / "campaign"):
        if (GUARD / "credit-stop.json").exists():
            _write(root / "closed.json", {"schema": SCHEMA, "status": "stopped_existing_credit_marker",
                                          "rounds": [], "provider_calls": 0})
            return 1
        cases = inventory.load_cases()
        if [case["meta"] for case in cases] != plan["cases"] or {
            case["meta"]["case_id"]: case["provenance"] for case in cases} != plan["card_provenance"]:
            raise ValueError("runtime source banks or public cohort differ from the frozen plan")
        incumbent = MechanismPolicy.from_dict(plan["initial_policy"])
        tried = {digest(asdict(incumbent))}
        selection_history, cache, rounds = [], {}, []
        status, error_type = "completed", None
        observer = repo_pair._helper("credit_role_v3.py")
        deadlines = repo_pair._helper("continue-003.py")
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, _interrupted)
        try:
            for number in range(1, plan["round_limit"] + 1):
                _assert_pins(plan)
                proposed = next(proposals(incumbent, tried, selection_history), None)
                if proposed is None:
                    status = "candidate_space_exhausted"
                    break
                name, candidate, reason = proposed
                tried.add(digest(asdict(candidate)))
                directory = root / f"round-{number:02d}"
                directory.mkdir()
                proposal = {"round": number, "setting": name, "reason": reason,
                            "prediction": "候选相对现行规则提高修复 T，且无 T 反转；R 仅观察。",
                            "incumbent": asdict(incumbent), "candidate": asdict(candidate)}
                _write(directory / "proposal.json", proposal)
                _progress(root, phase="round_proposed", **proposal)
                selections, traces = {}, []
                for case in cases:
                    key = case["meta"]["case_id"]
                    selections[key] = {"none": Selection((), "")}
                    for label, policy in (("incumbent", incumbent), ("candidate", candidate)):
                        _assert_pins(plan)
                        selections[key][label], trace = _select(case, policy,
                            directory / f"{case['meta']['repo_id']}-{label}-selection.json", cache, root)
                        _assert_pins(plan)
                        traces.append(trace)
                selection_history = traces
                flat = {label: PACKET_POLICY for label in ("none", "incumbent", "candidate")}
                native_plan = {"model": plan["model"], "policies": flat,
                               "evaluation_seconds": plan["evaluation_seconds"],
                               "policy_sha256s": {label: digest(policy) for label, policy in flat.items()},
                               "source_runner_pins": plan["source_runner_pins"], "cases": []}
                for case in cases:
                    row = case["meta"]
                    base = plan["controls"][row["case_id"]]
                    exposures = {label: repo_pair._packet_evidence(PACKET_POLICY, choice, case["question"])
                                 for label, choice in selections[row["case_id"]].items()}
                    order = ["none", "incumbent", "candidate"] if number % 2 else ["candidate", "incumbent", "none"]
                    native_plan["cases"].append({**row, "base_tree_sha256": base["base_tree_sha256"],
                        "baseline_commitments": base["checks"]["commitments"], "exposure": exposures,
                        "logical_arm_order": order})
                _write(directory / "plan.json", {**native_plan, "proposal": proposal,
                                                "campaign_plan_sha256": expected_sha})
                _assert_pins(plan)
                actual, results = {}, []
                for case, frozen in zip(cases, native_plan["cases"], strict=True):
                    key, row = frozen["case_id"], case["meta"]
                    physical = {}
                    key_dir = directory / "cases" / (row["repo_id"] + "-" + row["task_id"])
                    (key_dir / row["repo_id"]).mkdir(parents=True)
                    actual[key] = {}
                    if not any(choice.cards for choice in selections[key].values()):
                        results.append({"case_id": key, "status": "not_started_empty_in_all_arms"})
                        continue
                    spec, text, public = _case(row["repo_id"], row["task_id"])
                    if text != case["question"] or any(frozen[k] != v for k, v in public.items()):
                        raise ValueError("native task or base public identity changed")
                    for arm in frozen["logical_arm_order"]:
                        selection = selections[key][arm]
                        packet_sha = _sha(selection.body.encode())
                        if packet_sha in physical:
                            actual[key][arm] = physical[packet_sha]
                            continue
                        _assert_pins(plan)
                        _progress(root, phase="native_arm_starting", round=number, case_id=key,
                                  arm=arm, selected=[online._card_metadata(card) for card in selection.cards])
                        result = repo_pair._arm(native_plan, frozen, spec, text, arm, selection,
                            plan["controls"][key]["checks"], key_dir / row["repo_id"] / arm, observer.run_role)
                        credit = any([_credit(root, terminal, raise_stop=False) for terminal in result["roles"]])
                        stop = selection_trial._unscored_status(result, deadlines)
                        audited = audit_arm(key_dir, native_plan, frozen, arm, result, selection, text)
                        audited = _enrich_audit(audited, key_dir / row["repo_id"] / arm)
                        _write(key_dir / row["repo_id"] / arm / "independent-audit.json", audited)
                        _assert_pins(plan)
                        physical[packet_sha] = actual[key][arm] = audited
                        _progress(root, phase="native_arm_closed", round=number, case_id=key, arm=arm,
                                  target=audited["target"], regression=audited["regression"],
                                  delivered=audited["roles"], selected=audited["selected"])
                        if credit:
                            raise NativeStop("stopped_credit_exhausted")
                        if stop:
                            raise NativeStop(stop)
                    results.append({"case_id": key, "status": "scored",
                                    "logical_to_actual_run": {arm: a["run_id"] for arm, a in actual[key].items()},
                                    "targets": {arm: a["target"] for arm, a in actual[key].items()},
                                    "regression": {arm: a["regression"] for arm, a in actual[key].items()},
                                    "selected": {arm: a["selected"] for arm, a in actual[key].items()}})
                changed, ablations = [], []
                for case in cases:
                    by_arm = actual[case["meta"]["case_id"]]
                    if not by_arm:
                        continue
                    if by_arm["candidate"]["packet"] != by_arm["incumbent"]["packet"]:
                        changed.append((case, by_arm["incumbent"], by_arm["candidate"]))
                    if by_arm["candidate"]["packet"] != by_arm["none"]["packet"]:
                        ablations.append((case, by_arm["none"], by_arm["candidate"]))
                rule = _confirmation(asdict(incumbent), asdict(candidate), changed, plan["model"])
                memory = _confirmation({"mode": "none"}, {"mode": "selected_original_cards",
                                                          "policy": asdict(candidate)}, ablations, plan["model"])
                adopted = rule["decision"] == "recommend_adopt"
                _assert_pins(plan)
                summary = {**proposal, "status": "completed" if any(actual.values()) else "no_coding_started",
                           "coding_launched": bool(any(actual.values())), "results": results,
                           "rule_comparison": rule, "memory_vs_none": memory, "adopted": adopted,
                           "next_policy": asdict(candidate if adopted else incumbent)}
                _write(directory / "closed.json", summary)
                rounds.append(summary)
                if adopted:
                    incumbent = candidate
                _progress(root, phase="round_closed", round=number, setting=name, reason=reason,
                          adopted=adopted, rule_T=rule.get("target"), memory_vs_none_T=memory.get("target"))
        except NativeStop as error:
            status = str(error)
        except (Exception, SystemExit) as error:
            status, error_type = "stopped_execution_exception", type(error).__name__
        finally:
            for process in tuple(_ACTIVE_PROCESSES):
                _kill_owned(process)
        receipt = {"schema": SCHEMA, "plan_sha256": expected_sha, "status": status,
                   "error_type": error_type, "closed_rounds": rounds, "incumbent": asdict(incumbent),
                   "coding_rounds_completed": sum(row["coding_launched"] for row in rounds),
                   "production_promoted": False,
                   "partial_rounds_retained": True, "finished_at_utc": _now(),
                   "controller_os_wait": "external_observer_required"}
        _write(root / "closed.json", receipt)
        _progress(root, phase="controller_closed", status=status, closed_rounds=len(rounds), error_type=error_type)
        return int(status.startswith("stopped_"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--output", type=Path, required=True)
    rebind = sub.add_parser("refreeze")
    rebind.add_argument("--previous-plan", type=Path, required=True)
    rebind.add_argument("--previous-sha256", required=True)
    rebind.add_argument("--failure-closure", type=Path, required=True)
    rebind.add_argument("--output", type=Path, required=True)
    launch = sub.add_parser("run")
    launch.add_argument("--plan", type=Path, required=True)
    launch.add_argument("--plan-sha256", required=True)
    launch.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.output)
        return 0
    if args.command == "refreeze":
        refreeze(args.previous_plan, args.previous_sha256, args.failure_closure, args.output)
        return 0
    return run(args.plan, args.plan_sha256, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
