"""Finish unstarted frozen arms, recording isolated confirmed deadlines as UNKNOWN."""

import argparse
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import shutil
import signal

from tools.memory_rule_search.loop import canonical
from tools.memory_rule_search.matrix_decision import summarize
from tools.memory_rule_search.native_eval import _ACTIVE_PROCESSES, _interrupted, _kill_owned, _sha, _write
from tools.memory_rule_search.repo_matrix import (
    EXTENSION, EXTENSION_SHA256, SCHEMA, _base_key, _load_controls, _new_output,
    _plan, _prepare, _read_bound, _selection, _source_pins, load_extension,
)

HERE = Path(__file__).resolve().parent
PLAN_SHA = "e90af538c54cecb3533e414b1aa84208ace58cdc1c5a9b7a435a1119923779f1"
BASE_SHA = "b7e3bfc87c384169905bc5e3c68a5861f0348b9f017f8c611174b85ae6105c07"
ARM_SOURCE_SHA = "e5833457b056c76033dc169fbc3c5f517c7d156aac6bc8a9ebbb2cac2ea2b22e"
PRIOR_REQUEST_SHA = "6c0626a4bc7fb9d4c3522cb34ffe8c2e5e87df8d10d296a6cf801051320a804b"
PRIOR_CONTINUATION_SHA = "5c53e05fff7d000cae8f1274b2d8c12cc21218542da804d734ce4752d08badb6"
PRIOR_SHA = "bdd4b3783bc7c07f8e30a349d0ac7f127372d89185d1813fb3514f2512afab43"
PRIOR_FILES = (
    ("c3a6930eb18a28fcec1f4c1a4240ad02ea27d5eaf5868bec98646bb36e68213c",
     "da3b40408121d5ff99a5ce05320f2a188f9abe38ad91f3598c133305b41ad1e7"),
    ("5959a20cd0f653587ec27b8da0d90dfdc14dd25f4542b394e95ad2d56bf0502a",
     "34f39b77f914d566ce685d761baea77ff4d28f92519a42c8f3f654289f1ca12d"),
    ("275a47667f16843230b636b4d8255bd54e41578009a031e97ae019d124133cfd",
     "5acbd51c7ca3e59c0ec15158d724b20f7e7211e08e813c2cd7b54130917e6439"),
    ("12a5f625b79e260416813c6939992cad034a588977137dc97c9d4f58da1f4873",
     "c2e31617371108a3bbd29a9d49ac1760200aa7b7c1ad98de8cc22fadba932482"),
    ("6ca552ba0af8e6cae5df61485bd39d6f64380aee2bee1836f5fb3f34439b6cc4",
     "8ba425fe3e950d6b40e922c3ec7aa0483ac529fe1c6ac781b7652429f9e65d48"),
)
PRIOR_BUDGET_CASES = {("xarray/codex/rel-7220", "max1"),
                      ("pandas/codex/large-test-all-methods", "max2")}


def _coordinate(item):
    return {"case_id": item["case_id"], "arm": item["arm"]}


def _clean_deadline(result, *, formerly_scoped=False):
    roles = result["roles"]
    if result["checks"] is not None or result["candidate_tree_sha256"] is not None or len(roles) not in (1, 2):
        return False
    last = roles[-1]
    return (
        [role["role"] for role in roles] == ["implementation", "review"][:len(roles)]
        and all(role["stdin_submitted"] is True and role["owned_process_group_absent"] is True
                and role["jsonl_complete"] is True for role in roles)
        and all(role["completed"] is True and role["stop_cause"] is None for role in roles[:-1])
        and last["completed"] is False and last["exit_code"] == -9
        and last["stop"] == last["stop_cause"] == last["local_stop"] == last["original_stop_cause"] == "deadline"
        and last["credit_observation"] == "not_observed" and last["credit_terminal_error_count"] == 0
        and (formerly_scoped or last.get("provider_error_envelope_count") == 0)
        and last["events"].get("error", 0) == last["events"].get("turn.failed", 0) == 0
    )


def _prior(schedule, plan, baselines):
    root = HERE / "native-002"
    request = _read_bound(root / "request.json", PRIOR_REQUEST_SHA)
    continuation = _read_bound(root / "continuation.json", PRIOR_CONTINUATION_SHA)
    previous = _read_bound(root / "receipt.json", PRIOR_SHA)
    if (len(schedule) != 36 or plan["source_pins"] != _source_pins()
            or request["plan_sha256"] != PLAN_SHA or request["controls_sha256"] != BASE_SHA
            or continuation["plan_sha256"] != PLAN_SHA or continuation["continuation_source_sha256"] != ARM_SOURCE_SHA
            or previous["plan_sha256"] != PLAN_SHA or previous["status"] != "stopped_unscored_evidence"
            or len(previous["results"]) != len(PRIOR_FILES)):
        raise ValueError("previous authorized stop or frozen inputs differ")
    retained, budget, copies = [], [], []
    for index, (request_sha, result_sha) in enumerate(PRIOR_FILES):
        folder, _, _, case, arm, selection = schedule[index]
        source = root / folder / arm
        arm_request = _read_bound(source / "request.json", request_sha)
        result = _read_bound(source / "result.json", result_sha)
        coordinate = {"case_id": case["case_id"], "arm": arm}
        if (result != previous["results"][index] or _coordinate(result) != coordinate
                or _coordinate(arm_request) != coordinate or arm_request["selection"] != _selection(selection)
                or arm_request["base_tree_sha256"] != baselines[_base_key(case)]["base_tree_sha256"]
                or not all(role["stdin_submitted"] is True and role["owned_process_group_absent"] is True
                           for role in result["roles"])):
            raise ValueError("previous arm or its input differs")
        if (case["case_id"], arm) in PRIOR_BUDGET_CASES:
            if (source / "evaluation").exists() or result["checks"] is not None:
                raise ValueError("previous budget hold unexpectedly graded")
            if index == 0:
                # The exact first result predates the independent credit observer.
                if result["roles"][-1]["stop_cause"] != "deadline":
                    raise ValueError("first retained budget hold differs")
            elif not _clean_deadline(result, formerly_scoped=True):
                raise ValueError("second retained budget hold lacks independent credit/cleanup evidence")
            budget.append(coordinate)
        elif (type(result["checks"]["target"]) is not bool
              or not all(result["checks"]["lifecycle"].values())):
            raise ValueError("previous graded arm lacks valid evaluator closure")
        retained.append({**coordinate, "source_result_sha256": result_sha})
        copies.append((source, folder, arm, result_sha))
    remaining = schedule[len(PRIOR_FILES):]
    if any((root / item[0] / item[4]).exists() for item in remaining):
        raise ValueError("a previously registered arm would be repeated")
    return previous["results"], retained, budget, copies, remaining


def _freeze_code(pins):
    if any(_sha(path.read_bytes()) != sha for path, sha in pins.items()):
        raise ValueError("continuation source differs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--credit-role-sha256", required=True)
    args = parser.parse_args()
    previous_module_path = HERE / "continue-002.py"
    pins = {Path(__file__).resolve(): args.source_sha256, HERE / "credit_role_v3.py": args.credit_role_sha256,
            previous_module_path: ARM_SOURCE_SHA}
    _freeze_code(pins)
    previous_module = spec_from_file_location("frozen_card_cap_previous", previous_module_path)
    driver = module_from_spec(previous_module)
    previous_module.loader.exec_module(driver)
    from credit_role_v3 import run_role

    load_extension(EXTENSION, EXTENSION_SHA256)
    plan = _plan(HERE / "plan-002/plan.json", PLAN_SHA)
    baselines = _load_controls(HERE / "base-controls-002/receipt.json", BASE_SHA, PLAN_SHA)
    prepared = _prepare()
    if [case for _, _, case, _ in prepared] != plan["cases"]:
        raise ValueError("frozen preparation changed")
    results, retained, budget, copies, remaining = _prior(list(driver._scheduled(prepared)), plan, baselines)
    output = _new_output(HERE / "native-003")
    _write(output / "request.json", {"plan_sha256": PLAN_SHA, "controls_sha256": BASE_SHA})
    _write(output / "continuation.json", {
        "plan_sha256": PLAN_SHA, "prior_receipt_sha256": PRIOR_SHA, "prior_controller_os_exit": 1,
        "retained_results": retained, "initial_budget_unknown_results": budget,
        "new_native_arm_limit": len(remaining), "prior_arm_driver_sha256": ARM_SOURCE_SHA,
        "continuation_source_sha256": args.source_sha256, "credit_observer_source_sha256": args.credit_role_sha256,
        "scope": "only frozen unstarted arms; closed clean local deadlines retained UNKNOWN; explicit credit stops all",
    })
    for source, folder, arm, result_sha in copies:
        dest = output / folder / arm
        dest.mkdir(parents=True)
        for name in ("request.json", "result.json"):
            shutil.copyfile(source / name, dest / name)
        if _sha((dest / "result.json").read_bytes()) != result_sha:
            raise ValueError("retained result bytes differ")
    status = "completed_with_budget_unknowns"
    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, _interrupted)
        for name, spec, task_text, case, arm, selection in remaining:
            _freeze_code(pins)
            if plan["source_pins"] != _source_pins():
                raise ValueError("frozen evaluator or selector source differs")
            directory = output / name
            directory.mkdir(exist_ok=True)
            result = driver._arm(spec, case, task_text, arm, selection, baselines[_base_key(case)],
                                 directory / arm, run_role)
            results.append(result)
            _freeze_code(pins)
            if plan["source_pins"] != _source_pins():
                raise ValueError("frozen evaluator or selector source changed")
            if any(role["stop_cause"] == "provider_credit_exhausted" for role in result["roles"]):
                status = "stopped_credit_exhausted"
                break
            check = result["checks"]
            if check is None or check["target"] is None:
                if _clean_deadline(result):
                    budget.append(_coordinate(result))
                    continue
                status = "stopped_unscored_evidence"
                break
            if check["adapter_sha256"] != plan["source_pins"]["repo_checks.py"]:
                raise ValueError("actual evaluator differs from the frozen adapter")
    finally:
        for process in tuple(_ACTIVE_PROCESSES):
            _kill_owned(process)
    baseline_by_case = {case["case_id"]: baselines[_base_key(case)]["checks"] for case in plan["cases"]}
    summary = summarize(plan["cases"], baseline_by_case, results,
                        run_closed=status == "completed_with_budget_unknowns")
    _write(output / "receipt.json", {
        "schema": SCHEMA, "status": status, "plan_sha256": PLAN_SHA, "results": results, "summary": summary,
        "retained_results": retained, "budget_unknown_results": budget,
    })
    print(canonical({"status": status, "result_count": len(results), "budget_unknown_count": len(budget),
                     "summary": {key: value for key, value in summary.items() if key != "rows"}}))
    return int(status != "completed_with_budget_unknowns")


if __name__ == "__main__":
    raise SystemExit(main())
