"""Admit the two unstarted cells of one protected round and carry its history forward."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from types import FunctionType


ROOT = Path(__file__).resolve().parents[2]
CAMPAIGN = Path("artifacts/memory-rule-search/mechanism-rsi-until-tgain-or-100-20261128-001")
EPOCH = CAMPAIGN / "continuation-001"
ROUND = 19
LIMIT = 100
ROUND_DIR = CAMPAIGN / "rounds/round-019"
ORIGINAL = ROUND_DIR / "execution-001"
SUFFIX = EPOCH / "execution-001"
PLAN = EPOCH / "prepare-002/plan.json"
ADMISSION = EPOCH / "admission-001.json"
GO = EPOCH / "launch-go.json"
STITCH = EPOCH / "stitch-001.json"
SCHEMA = "personal-memory/four-cell-environment/v1"
SUFFIX_SCHEMA = "personal-memory/prompt-rsi-protected-suffix/v1"
AUTHORIZATION = {"path": str(CAMPAIGN / "authorization.json"),
                 "sha256": "c206a0445b167de34da4f3f4d5e70019d380be270711260e5c067d1b909ec670"}
SCHEMAS = {name: f"personal-memory/prompt-rsi-protected-{name}/v1"
           for name in ("source-freeze", "admission", "launch-go", "stitch", "suffix-closure", "prelaunch-green")}
ORDER = ("incumbent_none", "candidate_memory", "candidate_none", "incumbent_memory")
PARTIAL = ORIGINAL / "cells/candidate_memory/xarray/memory"
INCUMBENT = ORIGINAL / "cells/incumbent_none/xarray/none"
UNSCORED = "unscored_source_guard_unknown"
ROLES = ("implementation", "review")
HASH = re.compile(r"[0-9a-f]{64}\Z")
SOURCE_PATHS = frozenset(Path("tools/personal_memory") / f"{name}.py" for name in (
    "mechanism_campaign_continuation", "mechanism_campaign_continuation_reporting", "source_guard_diagnostics",
))
DEPS = frozenset(Path("tools/personal_memory") / f"{name}.py" for name in (
    "mechanism_campaign_reporting", "mechanism_environment_reporting", "mechanism_fourcell_reporting",
    "mechanism_ten_reporting", "prompt_campaign_close", "prompt_round_close",
    "prompt_campaign_awake", "prompt_round_awake", "external_history_run",
)) | {Path("src/agent_memory_lab/execution/learning_production_source.py"),
      *(Path("tools/memory_rule_search") / name for name in ("repo_pair.py", "repo_matrix.py", "repo_eval.py"))}
UNIT_SOURCE = Path("tests/unit/test_mechanism_campaign_continuation.py")
OBSERVER_SOURCE = Path("tools/personal_memory/source_guard_diagnostics.py")
GUARD_SOURCE = Path("src/agent_memory_lab/execution/learning_production_source.py")


def reference(path: Path, pin: str) -> dict:
    return {"path": str(path), "sha256": pin}


ORIGINAL_INPUTS = {
    "plan": reference(ROUND_DIR / "prepare-001/plan.json",
                      "12113a1792d06d57255ae46f22d9b51cffc28da51a0e964917c597291af0dabd"),
    "request": reference(ORIGINAL / "request.json",
                         "193846f89a1cedef7d04168517e648f4ead93bf3b9997fcb59e1b0304c713776"),
    "closed": reference(ORIGINAL / "closed.json",
                        "6c802f7ab418946138c7ecdaef2a54a640290f7e2240339e5a889b22f62f5b02"),
    "stop": reference(ORIGINAL / "stopped-round-audit.json",
                      "0355c7b846813156c1cda3220efce36e903e8c67da543a3e04eec63eb27b4a02"),
    "partial_owned": reference(ORIGINAL / "partial-candidate-independent-owned-001.json",
                               "be065e570566ad79f326e5ed0bab522111c7e3ce9b0d49b4d0e8a7efede84f12"),
    "prefix_publication": reference(CAMPAIGN / "rounds/round-018/publication-readback-001.json",
                                    "c9388e1c1847058deee41136f6e55e987dbb14b6902ba30c715c69b16fb2a0c0"),
    "incumbent_audit": reference(INCUMBENT / "independent-audit.json",
                                 "f018b263f0349699a09af10ae5dd669e31131ebd8a855a7a1e873948e6a27fe4"),
    "partial_request": reference(PARTIAL / "request.json",
                                  "9e8e194fb1caf3751ff1be0d88a888edf0c5fe94c4fd414cc771f442f5d3e668"),
    "launch": reference(ORIGINAL / "launch.json",
                         "ef9f62013f888c945327a5cf55d5d0fb52e7cce2f1e2ab3f54d3c6fdd0472c2f"),
    "launch_go": reference(ROUND_DIR / "launch-go.json",
                            "bf103036ffa62b97c95243c452e8a821685071e076791763e3d5053c0c2e6af5"),
    "awake_request": reference(ORIGINAL / "owned-awake-request.json",
                                "fc4ba1f03fb78d238a71483abce5cd03c6b78ded6929401c08d223180124e0d0"),
    "awake_closed": reference(ORIGINAL / "owned-awake-closed.json",
                               "83d97edd554aff4576fc67b9ddda909b2a0819605b2090afb91bf8f26f89fc8d"),
}
PARTIAL_TERMINALS = {
    "implementation": "39e1f79b5db229ae14498ae72916cc9a903de662fe2233440cb38f33aef70070",
    "review": "c9d16446481575a0726da57d2aaaa2f94a86f9ed7f8275b06a5787d28de0f837",
}


@dataclass(frozen=True)
class Predecessor:
    closed_ref: dict
    closure_ref: dict
    closed: dict
    plan: dict


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def absolute(path: Path) -> Path:
    path = Path(path)
    full = path if path.is_absolute() else ROOT / path
    require(full.is_relative_to(ROOT) and full.resolve() == full, "noncanonical project path")
    return full


def _read(path: Path) -> bytes:
    full = absolute(path)
    require(full.is_file() and full.stat().st_size <= 32 * 1024 * 1024, "expected a bounded ordinary file")
    return full.read_bytes()


def file_ref(path: Path) -> dict:
    full = absolute(path)
    return reference(full.relative_to(ROOT), sha256(_read(full)).hexdigest())


def _verify(ref: dict, path: Path | None = None) -> Path:
    require(type(ref) is dict and set(ref) == {"path", "sha256"} and type(ref["path"]) is str
            and type(ref["sha256"]) is str and HASH.fullmatch(ref["sha256"]), "invalid immutable reference")
    full = absolute(Path(ref["path"]))
    require(str(full.relative_to(ROOT)) == ref["path"] and (path is None or full == absolute(path))
            and file_ref(full) == ref, "immutable reference differs")
    return full


def load(ref: dict, path: Path | None = None) -> dict:
    raw = _read(_verify(ref, path))
    require(sha256(raw).hexdigest() == ref["sha256"], "metadata changed during read")
    result = json.loads(raw)
    require(type(result) is dict, "expected a metadata object")
    return result


def write_new(path: Path, value: dict | list):
    fd = os.open(absolute(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def isolated(function, **changes):
    clone = FunctionType(function.__code__, {**function.__globals__, **changes}, function.__name__,
                         function.__defaults__, function.__closure__)
    clone.__kwdefaults__ = function.__kwdefaults__
    return clone


def _cell_ids(rows):
    return tuple(row["cell_id"] for row in rows)


def _absent(row):
    return row.get("absent") is True and row.get("result") == "ESRCH"


def _directory_unstarted(path):
    full = absolute(path)
    return not full.exists() and not full.is_symlink()


def _threads(rows):
    slots = tuple(thread for row in rows for role in row["roles"].values() for thread in role["thread_sha256s"])
    require(all(type(item) is str and HASH.fullmatch(item) for item in slots) and len(set(slots)) == len(slots),
            "native threads are missing, invalid or reused")
    return set(slots)


def _verify_scored_binding(execution, row):
    directory = execution / "cells" / row["cell_id"] / "xarray" / row["arm"]
    require(absolute(row["directory"]) == absolute(directory)
            and load(file_ref(directory / "independent-audit.json")) == row,
            "actual cell audit differs from its controller")
    for role, evidence in row["roles"].items():
        require(role in ROLES, "unexpected actual role")
        _verify(reference(directory / f"{role}.json", evidence["receipt_sha256"]))
    checks = {"request.json": row["request_sha256"], "result.json": row["result_sha256"]}
    if row["status"] == "scored":
        checks |= {"evaluation/request.json": row["evaluation_request_sha256"],
                   "evaluation/result.json": row["evaluation_receipt_sha256"]}
    for name, pin in checks.items():
        _verify(reference(directory / name, pin))
    for name, pin in row["evidence_pins"].items():
        path = absolute(name)
        require(path.is_relative_to(absolute(directory)) and file_ref(path)["sha256"] == pin,
                "recorded actual scored evidence differs")


def _checker_ids(directory, role, pin, plan):
    path = directory / "verification" / role / "manifest.json"
    manifest = load(reference(path, pin), path)
    require(manifest["role"] == role
            and manifest["service_source_sha256"] == plan["source_pins"][
                "tools/personal_memory/validation_evidence_v2.py"], "actual checker manifest scope differs")
    runs = []
    for row in manifest["runs"]:
        pid, pgid, status = row["process_pid"], row["process_group_id"], row["exit_code"]
        require(type(pid) is type(pgid) is int and pid == pgid and pid > 1 and type(status) is int
                and row["process_reaped"] is row["process_group_absent"] is True,
                "registered checker has no typed process completion")
        runs.append((role, row["run"], pin, pid, pgid, status))
    return runs


def _exact_roster(expected, actual):
    return len(expected) == len(actual) == len(set(expected)) == len(set(actual)) and set(expected) == set(actual)


def _verify_owned_rosters(execution, rows, absence, plan):
    checkers, containers = [], []
    for row in rows:
        _verify_scored_binding(execution, row)
        name = row["cell_id"]
        directory = execution / "cells" / name / "xarray" / row["arm"]
        for role, evidence in row["validation"].items():
            pin = evidence["trusted_verification"]["manifest_sha256"]
            checkers.extend((name, *identity) for identity in _checker_ids(directory, role, pin, plan))
        if row["status"] == "scored":
            score_path = directory / "evaluation/result.json"
            evaluation_pin = row["evaluation_receipt_sha256"]
            score = load(reference(score_path, evaluation_pin), score_path)
            require(score["target"] is row["target"] and score["regression"] is row["regression"]
                    and score["status"] == "completed" and len(score["owned_evaluator_cleanup"]) == 2,
                    "scored cell has no exact two official evaluator registrations")
            for item in score["owned_evaluator_cleanup"]:
                require(item["created"] is item["removed"] is item["network_none"] is True
                        and HASH.fullmatch(item["container_id"]), "invalid official evaluator identity")
                containers.append((name, item["name"], item["container_id"], evaluation_pin))
    actual_checkers = [(item["cell_id"], item["role"], item["run"], item["journal_sha256"],
                        item["pid"], item["pgid"], item["recorded_os_exit_code"]) for item in absence["checker_queries"]]
    actual_containers = [(item["cell_id"], item["name"], item["container_id"], item["evaluation_receipt_sha256"])
                         for item in absence["evaluator_queries"]]
    require(_exact_roster(checkers, actual_checkers) and _exact_roster(containers, actual_containers)
            and len({item[4] for item in checkers}) == len(checkers)
            and len({item[1] for item in containers}) == len({item[2] for item in containers}) == len(containers)
            and all(_absent(item["pid_query"]) and _absent(item["pgid_query"]) for item in absence["checker_queries"])
            and all(item["absent"] is True for item in absence["evaluator_queries"]),
            "independent resource roster omits, duplicates or adds an actual owned identity")


def _original_launch(data):
    launch, go, start, awake = (data[key] for key in ("launch", "launch_go", "awake_request", "awake_closed"))
    plan = data["plan"]
    require(go["schema"] == "prompt-rsi-extended-launch-go/v1" and go["status"] == "READY_FOR_SINGLE_RUN"
            and go["authorization"] == AUTHORIZATION and go["plan_path"] == ORIGINAL_INPUTS["plan"]["path"]
            and go["plan_sha256"] == ORIGINAL_INPUTS["plan"]["sha256"] and go["proposal"] == plan["proposal"]
            and go["source_pins"] == plan["source_pins"] and go["new_provider_calls_before_launch"] == 0
            and go["round"] == launch["round"] == ROUND and go["global_round"] == launch["global_round"] == ROUND + 10
            and launch["schema"] == "prompt-rsi-native-launch/v1" and launch["launch_owner"] == "/root"
            and launch["plan_path"] == go["plan_path"] and launch["plan_sha256"] == go["plan_sha256"]
            and launch["launch_go_sha256"] == data["stop"]["launch_go_sha256"] == ORIGINAL_INPUTS["launch_go"]["sha256"]
            and launch["controller_exec_session"] == 34376 and launch["owned_awake_exec_session"] == 36975
            and launch["controller_pid"] == start["controller_pid"] == 502
            and start["helper_pid"] == 894 and start["caffeinate_pid"] == 895
            and launch["request_sha256"] == start["controller_request_sha256"] == ORIGINAL_INPUTS["request"]["sha256"]
            and start["controller_plan_sha256"] == go["plan_sha256"]
            and launch["owned_awake"] == start and all(awake[key] == value for key, value in start.items())
            and awake["argv"] == ["/usr/bin/caffeinate", "-i", "-w", "502"]
            and awake["caffeinate_os_exit"] == 0, "original launch, GO and awake commitments differ")


def _partial_roles(plan, partial):
    cell = plan["cells"][1]
    require(cell["cell_id"] == ORDER[1] and cell["arm"] == "memory", "invalid original partial slot")
    original_card = plan["original_card"]["memory_id"]
    roles, pins, owned = {}, {}, []
    witnesses = partial["manifest_refs"]
    require(len(witnesses) == 2 and tuple(row["role"] for row in witnesses) == ROLES,
            "partial checker roster differs")
    for witness in witnesses:
        role = witness["role"]
        path = PARTIAL / f"{role}.json"
        raw = load(reference(path, PARTIAL_TERMINALS[role]), path)
        exposure = cell["case"]["exposure"]["memory"][role]
        require(raw["role"] == role and raw["provider"] == "codex"
                and all(raw[key] == value for key, value in plan["model"].items())
                and raw["completed"] is raw["stdin_submitted"] is raw["jsonl_complete"]
                is raw["owned_process_group_absent"] is True
                and raw["exit_code"] == 0 and raw["stop_cause"] is None
                and raw["credit_observation"] == "not_observed"
                and raw["credit_terminal_error_count"] == raw["provider_error_envelope_count"] == 0
                and raw["stdin_sha256"] == exposure["stdin_sha256"] and raw["memory_sha256"] == exposure["sha256"]
                and len(raw["thread_sha256s"]) == 1, "partial native role no longer proves actual delivery")
        validation = PARTIAL / f"validation/{role}-validation.json"
        validation_ref = reference(validation, raw["validation_receipt_sha256"])
        _verify(validation_ref, validation)
        manifest = PARTIAL / f"verification/{role}/manifest.json"
        _verify(reference(manifest, witness["sha256"]), manifest)
        require(Path(witness["path"]) in (manifest, absolute(manifest)), "partial checker manifest path differs")
        owned.extend(_checker_ids(PARTIAL, role, witness["sha256"], plan))
        roles[role] = {"stdin_submitted": True, "thread_sha256s": raw["thread_sha256s"],
                       "packet": {"memory_ids": [original_card], "content_sha256": raw["memory_sha256"]},
                       "receipt_sha256": PARTIAL_TERMINALS[role], "original_card_sent": True}
        pins.update({str(path): PARTIAL_TERMINALS[role], str(validation): validation_ref["sha256"],
                     str(manifest): witness["sha256"]})
    observed = [(row["role"], row["run"], next(w["sha256"] for w in witnesses if w["role"] == row["role"]),
                 row["pid"], row["pgid"], row["recorded_exit"]) for row in partial["checker_queries"]]
    require(_exact_roster(owned, observed), "original partial exact checker observations differ from the two manifests")
    return roles, pins


def protected_original():
    """Verify only the exact old stop and the already acquired keyed observations."""
    data = {name: load(ref) for name, ref in ORIGINAL_INPUTS.items()}
    plan, request, closed, stop, partial = (data[key] for key in ("plan", "request", "closed", "stop", "partial_owned"))
    _original_launch(data)
    require(plan["schema"] == request["schema"] == closed["schema"] == SCHEMA
            and plan["authorization"] == AUTHORIZATION and plan["round_number"] == ROUND
            and _cell_ids(plan["cells"]) == ORDER
            and (plan["solver_seconds"], plan["review_reserve_seconds"], plan["evaluation_seconds"]) == (900, 240, 180)
            and plan["capture_new_cards"] is False and plan["regression"] == "observation_only"
            and request["os_pid"] == 502 and request["plan_path"] == ORIGINAL_INPUTS["plan"]["path"]
            and request["plan_sha256"] == closed["plan_sha256"] == ORIGINAL_INPUTS["plan"]["sha256"]
            and closed["status"] == stop["controller_status"] == "stopped_execution_exception"
            and closed["error_type"] == stop["error_type"] == "LearningProductionSourceError"
            and closed["active_or_partial_cell"] == stop["active_or_partial_cell"] == ORDER[1]
            and stop["credit"] == {"state": "not_confirmed"} and stop["active_or_partial_cleanup_unverified"] is True
            and stop["verified_registered_absence"] is False
            and closed["new_cards_written"] == 0 and closed["production_promoted"] is False
            and _cell_ids(closed["cells"]) == (ORDER[0],)
            and stop["registered_cell_prefix"] == [ORDER[0]]
            and partial["closed_sha256"] == stop["closed_sha256"] == ORIGINAL_INPUTS["closed"]["sha256"]
            and stop["request_sha256"] == ORIGINAL_INPUTS["request"]["sha256"], "original stopped stage differs")
    incumbent = closed["cells"][0]
    original_proof = stop["registered_prefix_observations"]
    require(incumbent["status"] == "scored" and incumbent["target"] is False and incumbent["regression"] is True
            and incumbent["credit_stop"] is False and incumbent["owned_absence_verified"] is True
            and set(incumbent["roles"]) == set(ROLES) and all(len(row["thread_sha256s"]) == 1
                                                            for row in incumbent["roles"].values())
            and data["incumbent_audit"] == incumbent
            and original_proof["verified"] is True and len(original_proof["evaluator_queries"]) == 2
            and all(row["absent"] is True for row in original_proof["evaluator_queries"])
            and all(_absent(query) for query in original_proof["top_pid_queries"])
            and all(_absent(row["pid_query"]) and _absent(row["pgid_query"])
                    for row in original_proof["checker_queries"]), "original scored cell or its owned proof differs")
    _verify_owned_rosters(ORIGINAL, [incumbent], original_proof, plan)
    require(stop["actual_waits"]["controller_exec_session"] == 34376
            and stop["actual_waits"]["controller_os_exit"] == 1 and stop["actual_waits"]["awake_exec_session"] == 36975
            and stop["actual_waits"]["awake_helper_os_exit"] == stop["caffeinate_os_exit"] == 0
            and partial["actual_controller_wait"] == {"exit": 1, "session": 34376}
            and partial["actual_awake_wait"] == {"exit": 0, "session": 36975}
            and partial["round"] == ROUND and partial["native_pids_independently_available"] is False
            and partial["global_resource_enumeration"] is False
            and partial["permission_denied_counted_as_absent"] is False
            and partial["all_registered_pid_and_groups_absent"] is True
            and len(partial["top_pid_queries"]) == 3
            and {row["role"]: row["pid"] for row in partial["top_pid_queries"]}
            == {"controller": 502, "awake_helper": 894, "caffeinate": 895}
            and all(_absent(row) for row in partial["top_pid_queries"])
            and len(partial["checker_queries"]) == 11
            and all(_absent(row["pid_query"]) and _absent(row["pgid_query"])
                    for row in partial["checker_queries"])
            and len(partial["exact_owned_workspace_observations"]) == 2
            and all(row["absent"] is True for row in partial["exact_owned_workspace_observations"].values()),
            "original partial cleanup proof differs")
    # The original execution cannot be resumed or given new evidence.
    require(all(_directory_unstarted(ORIGINAL / "cells" / cell) for cell in ORDER[2:])
            and all(_directory_unstarted(PARTIAL / name) for name in ("evaluation", "result.json",
                                                                     "independent-audit.json")),
            "the sealed original unstarted/unscored boundary differs")
    roles, pins = _partial_roles(plan, partial)
    cell = plan["cells"][1]
    case = cell["case"]
    require(data["partial_request"] == {"case_id": case["case_id"], "arm": "memory",
                                       "exposure": case["exposure"]["memory"],
                                       "policy_sha256": cell["native_plan"]["policy_sha256s"]["memory"],
                                       "base_tree_sha256": case["base_tree_sha256"]},
            "original candidate MEMORY request differs from frozen input and exposure")
    pins[ORIGINAL_INPUTS["partial_request"]["path"]] = ORIGINAL_INPUTS["partial_request"]["sha256"]
    missing = {"cell_id": ORDER[1], "protocol": "candidate", "arm": "memory", "status": UNSCORED,
               "target": None, "regression": None, "credit_stop": False, "roles": roles,
               "cause": "unknown", "phase": "unknown", "owned_absence_verified": False,
               "recorded_process_group_absent": True, "native_numeric_pid_independently_available": False,
               "evidence_pins": pins}
    require(len(_threads([incumbent, missing])) == 4, "required original role threads differ")
    return plan, [incumbent, missing]


def expected_suffix_plan(original_plan):
    return {"schema": SUFFIX_SCHEMA, "authority": AUTHORIZATION, "round": ROUND, "global_round": ROUND + 10,
            "old_inputs": ORIGINAL_INPUTS, "execute_cell_ids": list(ORDER[2:]),
            "scored_original_cell_ids": [ORDER[0]], "unscored_original_cell": ORDER[1],
            "original_cell_rows": original_plan["cells"][2:], "original_card": original_plan["original_card"],
            "environment": original_plan["environment"], "model": original_plan["model"],
            "budgets_seconds": {"solver": 900, "review_reserve": 240, "evaluation": 180},
            "primary_limit": 400, "native_role_limit": 800, "regression": "observation_only"}


def expected_sources(original_plan):
    return {**original_plan["source_pins"], **{str(path): file_ref(path)["sha256"] for path in SOURCE_PATHS}}


def verify_freeze(ref, original_plan):
    path = Path(ref["path"])
    revision = re.fullmatch(r"source-freeze-([0-9]{3})\.json", path.name)
    require(path.parent == EPOCH and revision is not None and int(revision[1]) >= 1, "noncanonical source freeze")
    freeze = load(ref, path)
    require(freeze["schema"] == SCHEMAS["source-freeze"] and freeze["original_plan"] == ORIGINAL_INPUTS["plan"]
            and freeze["paid_sources"] == expected_sources(original_plan)
            and set(freeze["auxiliary_sources"]) == {str(path) for path in DEPS}
            and set(freeze["new_source_archive"]) == {str(path) for path in SOURCE_PATHS},
            "continuation source roster differs")
    for table in (freeze["paid_sources"], freeze["auxiliary_sources"]):
        for path, pin in table.items():
            _verify(reference(Path(path), pin))
    for name, archive in freeze["new_source_archive"].items():
        require(archive["sha256"] == freeze["paid_sources"][name], "archive source does not match its frozen input")
        _verify(archive, EPOCH / f"source-archive-{revision[1]}" / Path(name).name)
    return freeze


def verify_admission():
    original_plan, original_rows = protected_original()
    admission_ref = file_ref(ADMISSION)
    admission = load(admission_ref, ADMISSION)
    require(admission["schema"] == SCHEMAS["admission"] and admission["issuer"] == "/root"
            and admission["status"] == "ADMIT_ORIGINAL_UNSTARTED_SUFFIX_ONLY"
            and admission["authority"] == AUTHORIZATION and admission["old_inputs"] == ORIGINAL_INPUTS
            and admission["unscored_original_cell"] == ORDER[1] and admission["unscored_status"] == UNSCORED
            and admission["old_trigger"] == "unknown" and admission["suffix_order"] == list(ORDER[2:]),
            "exact administrative disposition is required")
    load(AUTHORIZATION)
    suffix_plan = load(admission["plan"], PLAN)
    require(suffix_plan == expected_suffix_plan(original_plan), "suffix would change a frozen input or cell roster")
    verify_freeze(admission["source_freeze"], original_plan)
    return admission_ref, admission, original_plan, original_rows


def verify_go(pin, admission_ref, admission):
    go_ref = reference(GO, pin)
    go = load(go_ref, GO)
    require(go["schema"] == SCHEMAS["launch-go"] and go["status"] == "READY_FOR_SINGLE_RUN"
            and go["issuer"] == "/root" and go["admission"] == admission_ref and go["plan"] == admission["plan"]
            and go["source_freeze"] == admission["source_freeze"], "exact Root launch GO is required")
    evidence_ref = go["green_evidence"]
    require(Path(evidence_ref["path"]).parent == EPOCH and
            re.fullmatch(r"prelaunch-green-[0-9]{3}\.json", Path(evidence_ref["path"]).name),
            "GO must pin exact local prelaunch outcome")
    green = load(evidence_ref)
    require(green["schema"] == SCHEMAS["prelaunch-green"] and green["status"] == "verified_local_prelaunch_green"
            and green["issuer"] == "/root" and green["plan"] == admission["plan"]
            and green["source_freeze"] == admission["source_freeze"]
            and all(green[key] == go[key] for key in ("independent_review", "unit_green", "telemetry_fixture_green"))
            and green["telemetry_guard_rejected_and_recorded"] is True and green["independent_review_passed"] is True
            and all(type(green[key]) is int and green[key] == 0 for key in (
                "unit_os_exit", "telemetry_os_exit", "provider_or_docker_calls")),
            "GO does not bind the observed test, guard fixture and independent review")
    for key in ("independent_review", "unit_green", "telemetry_fixture_green"):
        require(Path(go[key]["path"]).is_relative_to(EPOCH), "GO proof must be local to the continuation")
        _verify(go[key])
    frozen = load(admission["source_freeze"])
    require(green["observer_source"] == reference(OBSERVER_SOURCE, frozen["paid_sources"][str(OBSERVER_SOURCE)]),
            "guard fixture does not bind the frozen observer source")
    fixture = Path(green["telemetry_fixture_source"]["path"])
    revision = re.fullmatch(r"public_guard_telemetry_fixture_([0-9]{3})\.py", fixture.name)
    require(fixture.parent == EPOCH / "engineering" and revision is not None and int(revision[1]) >= 2,
            "telemetry proof must use a new fixture, preserving the failed first fixture")
    for name, path in (("unit_source", UNIT_SOURCE), ("telemetry_fixture_source", fixture),
                       ("observer_source", OBSERVER_SOURCE)):
        _verify(green[name], path)
    return go_ref


def cell_identity(plan, cell):
    identity = f"{plan['round_number']}:{cell['cell_id']}:{cell['case']['task_sha256']}"
    return sha256(identity.encode()).hexdigest()


def guard_diagnostic(path, *, error_type, controller_status, identity, guard_pin):
    """Read only safe enum evidence, leaving the original stop valid if capture failed."""
    try:
        if _directory_unstarted(path):
            status = "capture_failed_or_missing" if error_type in {"LearningProductionSourceError", "ValueError"} else "not_observed"
            return None, status
        ref = file_ref(path)
        record = load(ref, path)
        fields = {"schema", "scope", "reason", "guard_substage", "error_type", "phase", "phase_evidence",
                  "guard_source_sha256", "guard_code_and_source_pin_match", "case_identity_sha256",
                  "source_root_identity_sha256", "entry_identity", "target", "regression", "original_exception_rethrown",
                  "observer_modified_candidate", "observer_retried_candidate_tree_hash", "observer_copied_candidate_tree",
                  "observer_read_or_copied_symlink_target", "raw_exception_message_path_locals_or_content_recorded",
                  "observed_monotonic_ns"}
        common = (controller_status != "completed" and set(record) == fields
                  and record["schema"] == "personal-memory/source-guard-diagnostics/v1"
                  and record["scope"] == "local_research_only_guard_metadata"
                  and record["case_identity_sha256"] == identity and identity is not None
                  and record["guard_source_sha256"] == guard_pin
                  and type(record["observed_monotonic_ns"]) is int
                  and record["original_exception_rethrown"] is True
                  and all(record[key] is None for key in ("source_root_identity_sha256", "entry_identity", "target", "regression"))
                  and all(record[key] is False for key in ("observer_modified_candidate", "observer_retried_candidate_tree_hash",
                                                         "observer_copied_candidate_tree", "observer_read_or_copied_symlink_target",
                                                         "raw_exception_message_path_locals_or_content_recorded")))
        if not common:
            return None, "capture_failed_or_mismatched"
        if record["reason"] == record["error_type"] == "UNCLASSIFIED":
            if record["phase"] == record["phase_evidence"] == record["guard_substage"] == "unknown":
                return ref, "unclassified_original_stop"
            return None, "capture_failed_or_mismatched"
        from . import source_guard_diagnostics as schema

        classified = {(entry[0], entry[2], entry[3]) for entry in schema._GUARD_SITES.values()}
        phase = record["phase"]
        if (record["guard_code_and_source_pin_match"] is True and record["error_type"] == error_type
                and (error_type, record["reason"], record["guard_substage"]) in classified and phase in schema.PHASES
                and record["phase_evidence"] == ("unknown" if phase == "unknown" else "verified_exact_code_and_line")):
            return ref, "classified_original_guard_stop"
    except (ValueError, OSError, KeyError, TypeError, ImportError):
        pass
    return None, "capture_failed_or_mismatched"


def _suffix_results(closed, admission, *, allow_stopped=False):
    rows = closed["cells"]
    require(closed["schema"] == SUFFIX_SCHEMA and closed["plan_sha256"] == admission["plan"]["sha256"]
            and closed["new_cards_written"] == 0 and closed["production_promoted"] is False
            and _cell_ids(rows) == ORDER[2:2 + len(rows)] and len(rows) <= 2, "invalid exact suffix terminal record")
    if not allow_stopped:
        require(closed["status"] == "completed" and closed["active_or_partial_cell"] is None
                and closed["error_type"] is None and len(rows) == 2, "suffix did not close both original slots")
    for row in rows:
        if allow_stopped and (row["status"] not in {"scored", "budget_unknown"} or row["credit_stop"]):
            continue
        require(row["credit_stop"] is False and row["owned_absence_verified"] is True
                and ((row["status"] == "scored" and type(row["target"]) is bool
                      and (row["regression"] is None or type(row["regression"]) is bool))
                     or (row["status"] == "budget_unknown" and row["target"] is row["regression"] is None)),
                "unsupported suffix result")
    return rows


def _no_adoption(rows, decide):
    decision = decide(rows)
    require(decision["protocol_adoption"] == "inconclusive" and decision["memory_benefit"] == "unknown"
            and decision["all_four_T_known"] is False and decision["targets"][ORDER[1]] is None
            and decision["production_promoted"] is False and decision["regression_used_for_adoption"] is False,
            "a permanently unscored cell cannot support an adoption")
    return decision


def verified_stitch():
    """Single read-only validator consumed by later run, close, proposal and display."""
    admission_ref, admission, original_plan, original_rows = verify_admission()
    stitch_ref = file_ref(STITCH)
    stitch = load(stitch_ref, STITCH)
    require(stitch["schema"] == SCHEMAS["stitch"] and stitch["status"] == "verified_two_segment_round"
            and stitch["round"] == ROUND and stitch["admission"] == admission_ref
            and stitch["original_closed"] == ORIGINAL_INPUTS["closed"]
            and stitch["original_stopped_audit"] == ORIGINAL_INPUTS["stop"]
            and stitch["unscored_original_cell"] == ORDER[1], "invalid logical round stitch")
    proof = load(stitch["suffix_closure"], SUFFIX / "controller-closure.json")
    request = load(proof["suffix_request"], SUFFIX / "request.json")
    closed = load(proof["suffix_closed"], SUFFIX / "closed.json")
    require(proof["schema"] == SCHEMAS["suffix-closure"] and proof["status"] == "verified_closed_suffix"
            and proof["admission"] == admission_ref and proof["plan"] == admission["plan"]
            and all(type(proof[key]) is int and proof[key] == 0 for key in (
                "controller_os_exit", "awake_helper_os_exit", "caffeinate_os_exit"))
            and proof["controller_pid"] == request["os_pid"] and type(request["os_pid"]) is int
            and request["os_pid"] > 1 and type(proof["controller_exec_session"]) is int
            and type(proof["awake_exec_session"]) is int and 0 < proof["controller_exec_session"] != proof["awake_exec_session"] > 0
            and request["schema"] == SCHEMA and request["plan_path"] == admission["plan"]["path"]
            and request["plan_sha256"] == admission["plan"]["sha256"] and request["launch_go"] == proof["launch_go"]
            and proof["owned_absence_verified"] is True, "suffix lacks its actual stopped process at successful closure")
    require(_directory_unstarted(SUFFIX / "credit-stop.json"), "the suffix has a credit stop marker")
    verify_go(proof["launch_go"]["sha256"], admission_ref, admission)
    absence = load(proof["independent_owned_closure"], SUFFIX / "independent-owned-closure.json")
    launch = load(proof["launch"], SUFFIX / "launch.json")
    awake = load(proof["owned_awake_closed"], SUFFIX / "owned-awake-closed.json")
    awake_start = load(proof["owned_awake_request"], SUFFIX / "owned-awake-request.json")
    require(absence["verified"] is True and absence["closed_sha256"] == proof["suffix_closed"]["sha256"]
            and absence["request_sha256"] == proof["suffix_request"]["sha256"]
            and absence["permission_denied_counted_as_absent"] is False
            and absence["global_resource_enumeration"] is False and len(absence["top_pid_queries"]) == 3
            and {row["role"] for row in absence["top_pid_queries"]} == {"controller", "awake_helper", "caffeinate"}
            and all(_absent(row) for row in absence["top_pid_queries"])
            and all(row["pid"] == request["os_pid"] for row in absence["top_pid_queries"] if row["role"] == "controller")
            and all(_absent(row["pid_query"]) and _absent(row["pgid_query"]) for row in absence["checker_queries"])
            and all(row["absent"] is True for row in absence["evaluator_queries"])
            and all(absence["actual_waits"][key] == proof[key] for key in (
                "controller_os_exit", "awake_helper_os_exit", "controller_exec_session", "awake_exec_session")),
            "suffix owned observations do not bind both actual waits")
    top = {row["role"]: row["pid"] for row in absence["top_pid_queries"]}
    require(launch["request_sha256"] == awake["controller_request_sha256"] == proof["suffix_request"]["sha256"]
            and launch["launch_go_sha256"] == proof["launch_go"]["sha256"]
            and launch["plan_sha256"] == awake["controller_plan_sha256"] == admission["plan"]["sha256"]
            and launch["plan_path"] == admission["plan"]["path"] and launch["launch_owner"] == "/root"
            and launch["controller_exec_session"] == proof["controller_exec_session"]
            and launch["owned_awake_exec_session"] == proof["awake_exec_session"]
            and launch["owned_awake"] == awake_start and all(awake[key] == value for key, value in awake_start.items())
            and launch["controller_pid"] == awake["controller_pid"] == top["controller"]
            and awake["helper_pid"] == top["awake_helper"] and awake["caffeinate_pid"] == top["caffeinate"]
            and awake["caffeinate_os_exit"] == 0, "suffix launch and awake evidence differ")
    terminal = _suffix_results(closed, admission)
    _verify_owned_rosters(SUFFIX, terminal, absence, original_plan)
    require(proof["previous_threads_checked"] == 236 and proof["new_threads_checked"] == len(_threads(terminal))
            and proof["formal_scored_cells"] == sum(row["status"] == "scored" for row in terminal),
            "suffix score and role accounting differ")
    rows = [*original_rows, *terminal]
    require(len(_threads(rows)) <= len(ORDER) * len(ROLES) and stitch["decision"]["protocol_adoption"] == "inconclusive"
            and stitch["decision"]["memory_benefit"] == "unknown" and stitch["decision"]["all_four_T_known"] is False
            and stitch["decision"]["targets"] == {row["cell_id"]: row["target"] for row in rows}
            and stitch["decision"]["regression_used_for_adoption"] is False
            and stitch["decision"]["production_promoted"] is False, "stitched scores or decision differ")
    return Predecessor(stitch_ref, stitch["suffix_closure"],
                       {"status": "verified_two_segment_round", "cells": rows, "decision": stitch["decision"]}, original_plan)


def _next_number(number):
    require(type(number) is int and ROUND < number <= LIMIT, "only ordinary continuation rounds 20–100 are admitted")
    return number


def _native():
    from . import mechanism_prompt_campaign as campaign

    return campaign


def prefix_threads(campaign, original_plan):
    proposal = campaign._pinned(original_plan["proposal"])
    _, threads = campaign._history_state(proposal)
    require(len(threads) == 232, "the original exact prefix no longer binds its 232 native threads")
    return threads


def _with_fresh(threads, rows):
    new = _threads(rows)
    require(threads.isdisjoint(new), "role thread was reused across the protected boundary")
    return threads | new


def _arm_wrapper(campaign, freeze):
    from agent_memory_lab.execution.learning_production_source import (
        LearningProductionSourceError,
        candidate_tree_sha256,
    )
    from .mechanism_environment_bindings import EnvironmentBindings
    from .source_guard_diagnostics import PhaseSite, SourceGuardObserver

    guard = Path("src/agent_memory_lab/execution/learning_production_source.py")
    pair = Path("tools/memory_rule_search/repo_pair.py")
    environment = Path("tools/personal_memory/mechanism_environment_bindings.py")
    source_pins = {**freeze["auxiliary_sources"], **freeze["paid_sources"]}
    site = (
        ("public_base_checkout_hash", campaign.prior.repo_pair._arm, 206, pair),
        ("candidate_initial_hash_after_roles", campaign.prior.repo_pair._arm, 232, pair),
        ("candidate_expected_hash_before_evaluator", EnvironmentBindings._checks, 168, environment),
        ("candidate_post_evaluator_rehash", campaign.prior.repo_pair._arm, 234, pair),
    )
    phase_sites = tuple(PhaseSite(name, function.__code__, line, absolute(path), source_pins[str(path)])
                        for name, function, line, path in site)

    def arm(plan, frozen, proposal, spec, question, cell, root, threads):
        observer = SourceGuardObserver(guard=candidate_tree_sha256, guard_error_type=LearningProductionSourceError,
                                       guard_source_path=absolute(guard), guard_source_sha256=source_pins[str(guard)],
                                       phase_sites=phase_sites, case_identity_sha256=cell_identity(plan, cell))
        return observer.observe(lambda: campaign._arm(plan, frozen, proposal, spec, question, cell, root, threads),
                                output=root / "source-guard-stop.json")

    return arm


def native_epoch(campaign, freeze):
    def verified(round_dir, number, *, anchor=None):
        if number == ROUND:
            require(anchor is None and round_dir == ROUND_DIR, "the stitch is limited to the exact protected round")
            return verified_stitch()
        return campaign._verified_round(round_dir, number, anchor=anchor)

    history = isolated(campaign._history_state, _verified_round=verified)

    def metadata(function):
        return isolated(function, _authority=campaign._authority, _sources=lambda: freeze["paid_sources"],
                        _round_path=campaign._round_path, _environment_path=campaign._environment_path,
                        _history=history, _protocol=campaign._protocol, _ref=campaign._ref,
                        _pinned=campaign._pinned, validate=validate)

    validate = isolated(campaign.validate, _legacy_metadata=metadata)
    prepare = isolated(campaign.prepare, _legacy_metadata=metadata)
    return history, validate, prepare


def _credit_open(campaign):
    campaign._credit_open(absolute(ORIGINAL))
    campaign._credit_open(absolute(SUFFIX))


def run_suffix(plan_pin, go_pin):
    # Validate pure evidence before importing execution code or acquiring the established lane.
    require(_directory_unstarted(SUFFIX), "registered suffix cannot be resumed")
    admission_ref, admission, original_plan, rows = verify_admission()
    require(admission["plan"]["sha256"] == plan_pin, "wrong suffix plan pin")
    go_ref = verify_go(go_pin, admission_ref, admission)
    freeze = verify_freeze(admission["source_freeze"], original_plan)
    campaign = _native()
    _credit_open(campaign)
    arm = _arm_wrapper(campaign, freeze)
    scored, status, error, active = [], "completed", None, None
    with ExitStack() as stack:
        # These are the existing two locks. No additional lock wraps campaign.run.
        for lock in (campaign.prior.base.GUARD, campaign.prior.base.GUARD / "campaign"):
            stack.enter_context(campaign.prior._lock(lock))
        require(_directory_unstarted(SUFFIX), "registered suffix cannot be resumed")
        require(verify_admission()[0] == admission_ref and verify_go(go_pin, admission_ref, admission) == go_ref,
                "suffix approval changed before registration")
        _credit_open(campaign)
        frozen, proposal, spec, question = campaign.validate(original_plan)
        threads = _with_fresh(prefix_threads(campaign, original_plan), rows)
        root = campaign.prior.repo_pair._new_output(absolute(SUFFIX))
        write_new(root / "request.json", {"schema": SCHEMA, "plan_sha256": plan_pin, "plan_path": str(PLAN),
                                          "launch_go": go_ref, "os_pid": os.getpid(),
                                          "started_at_utc": campaign.prior.base._now()})
        (root / "cells").mkdir()
        try:
            for cell in original_plan["cells"][2:]:
                _credit_open(campaign)
                require(verify_admission()[0] == admission_ref, "source or approval changed during the suffix")
                active = cell["cell_id"]
                campaign.prior.base._progress(root, phase="cell_starting", cell_id=active, protocol=cell["protocol"],
                                              arm=cell["arm"], completed_cells=len(scored))
                row = arm(original_plan, frozen, proposal, spec, question, cell, root, threads)
                scored.append(row)
                campaign.prior.base._progress(root, phase="cell_closed", cell_id=active, target=row["target"],
                                              regression=row["regression"], status=row["status"],
                                              completed_cells=len(scored))
                active = None
                if row["credit_stop"]:
                    raise campaign.prior.base.NativeStop("stopped_credit_exhausted")
                _credit_open(campaign)
        except campaign.prior.base.NativeStop as exc:
            status = str(exc)
        except (Exception, SystemExit) as exc:
            status = ("stopped_credit_exhausted" if (root / "credit-stop.json").exists()
                      else "stopped_execution_exception")
            error = type(exc).__name__
        finally:
            for process in tuple(campaign.prior.base._ACTIVE_PROCESSES):
                campaign.prior.base._kill_owned(process)
        active_cell = next((cell for cell in original_plan["cells"] if cell["cell_id"] == active), None)
        diagnostic, diagnostic_status = guard_diagnostic(
            root / "source-guard-stop.json", error_type=error, controller_status=status,
            identity=cell_identity(original_plan, active_cell) if active_cell else None,
            guard_pin=freeze["auxiliary_sources"][str(GUARD_SOURCE)])
        decision = _no_adoption([*rows, *scored], campaign.prior.decide)
        write_new(root / "closed.json", {
            "schema": SUFFIX_SCHEMA, "plan_sha256": plan_pin, "status": status,
            "active_or_partial_cell": active, "error_type": error, "cells": scored, "decision": decision,
            "source_guard_diagnostic": diagnostic, "source_guard_diagnostic_status": diagnostic_status,
            "new_cards_written": 0, "production_promoted": False, "controller_os_wait": "external_observer_required",
        })
        campaign.prior.base._progress(root, phase="controller_closed", status=status,
                                      completed_cells=len(scored), error_type=error, decision=decision)
    return int(status != "completed")


def prepare_round(proposal, output):
    from .mechanism_campaign_continuation_reporting import inspect_proposal

    _, admission, original, _ = verify_admission()
    verified_stitch()
    freeze = verify_freeze(admission["source_freeze"], original)
    campaign = _native()
    _credit_open(campaign)
    proposal_value = campaign._read_proposal(file_ref(proposal))
    _next_number(proposal_value["round"])
    _, _, prepare = native_epoch(campaign, freeze)
    plan = prepare(absolute(AUTHORIZATION["path"]), AUTHORIZATION["sha256"], proposal, output)
    inspect_proposal(absolute(output).parent, plan)
    return plan


def archive_round_sources(plan_path, pin):
    """Validate eight previews and write the original archive format with the new source roster."""
    from . import prompt_round_close as closure
    from .mechanism_campaign_continuation_reporting import inspect_proposal

    plan_path = absolute(plan_path)
    plan = load(reference(plan_path.relative_to(ROOT), pin), plan_path)
    number = _next_number(plan["round_number"])
    require(plan_path.parent.parent == absolute(CAMPAIGN / "rounds" / f"round-{number:03d}")
            and plan_path.name == "plan.json" and re.fullmatch(r"prepare-[0-9]{3}", plan_path.parent.name)
            and _directory_unstarted(plan_path.parent.parent / "execution-001"),
            "archive only the exact unstarted prepared round")
    _, admission, original_plan, _ = verify_admission()
    freeze = verify_freeze(admission["source_freeze"], original_plan)
    require(plan["source_pins"] == freeze["paid_sources"] and _cell_ids(plan["cells"]) == ORDER,
            "prepared round does not bind the full paid source roster")
    _, protocols = inspect_proposal(plan_path.parent.parent, plan)
    for cell in plan["cells"]:
        for role in ROLES:
            closure._prompt(cell, role, protocols[cell["protocol"]], cell["case"]["exposure"][cell["arm"]][role], plan_path)
    folder = plan_path.parent / "source-archive"
    manifest = plan_path.parent / "source-archive.json"
    require(_directory_unstarted(folder) and _directory_unstarted(manifest), "the archive is exclusive")
    names = {Path(path).name for path in plan["source_pins"]}
    require(len(names) == len(plan["source_pins"]), "archive source basename collision")
    folder.mkdir(exist_ok=False)
    entries = []
    for path, digest in sorted(plan["source_pins"].items()):
        source = _verify(reference(Path(path), digest))
        target = folder / source.name
        raw = _read(source)
        require(sha256(raw).hexdigest() == digest, "archive source changed during read")
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
        require(file_ref(target)["sha256"] == digest, "archived bytes differ")
        entries.append({"source": path, "archive": str(target.relative_to(ROOT)), "sha256": digest})
    write_new(manifest, entries)
    return file_ref(manifest)


def run_round(path, pin, output, go_pin):
    from .mechanism_campaign_continuation_reporting import preflight_round_go

    _, admission, original, _ = verify_admission()
    verified_stitch()
    freeze = verify_freeze(admission["source_freeze"], original)
    campaign = _native()
    history, validate, _ = native_epoch(campaign, freeze)
    plan_ref = reference(absolute(path).relative_to(ROOT), pin)
    plan = load(plan_ref)
    _next_number(plan["round_number"])
    _credit_open(campaign)

    def validate_under_lane(candidate):
        require(candidate == plan, "registered continuation plan differs")
        _credit_open(campaign)
        preflight_round_go(path, pin, go_pin, candidate)
        return validate(candidate)

    run = isolated(campaign.run, _history_state=history, validate=validate_under_lane,
                   _arm=_arm_wrapper(campaign, freeze))
    return run(path, pin, output, AUTHORIZATION["sha256"])


def hold_suffix_awake(pid, request_pin):
    from . import prompt_campaign_awake

    execution = absolute(SUFFIX)
    request = load(reference(SUFFIX / "request.json", request_pin), SUFFIX / "request.json")
    require(request["os_pid"] == pid and request["plan_path"] == str(PLAN)
            and request["schema"] == SCHEMA, "suffix awake helper requires the exact registered PID and plan")
    admission_ref, admission, _, _ = verify_admission()
    require(request["launch_go"] == verify_go(request["launch_go"]["sha256"], admission_ref, admission),
            "suffix awake helper lacks the same Root GO")

    def exact_directory(path):
        require(absolute(path) == execution and execution.is_dir(), "unexpected awake directory")
        return execution

    hold = isolated(prompt_campaign_awake.hold_awake, _execution_directory=exact_directory)
    return hold(execution, pid, request_pin)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    suffix = commands.add_parser("run-suffix")
    suffix.add_argument("--plan-sha256", required=True)
    suffix.add_argument("--launch-go-sha256", required=True)
    awake = commands.add_parser("hold-suffix-awake")
    awake.add_argument("--controller-pid", required=True, type=int)
    awake.add_argument("--request-sha256", required=True)
    prepare = commands.add_parser("prepare-round")
    prepare.add_argument("--proposal", required=True, type=Path)
    prepare.add_argument("--output", required=True, type=Path)
    archive = commands.add_parser("archive-round")
    archive.add_argument("--plan", required=True, type=Path)
    archive.add_argument("--plan-sha256", required=True)
    normal = commands.add_parser("run-round")
    normal.add_argument("--plan", required=True, type=Path)
    normal.add_argument("--plan-sha256", required=True)
    normal.add_argument("--launch-go-sha256", required=True)
    normal.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.command == "run-suffix":
        return run_suffix(args.plan_sha256, args.launch_go_sha256)
    if args.command == "hold-suffix-awake":
        return hold_suffix_awake(args.controller_pid, args.request_sha256)
    if args.command == "prepare-round":
        prepare_round(args.proposal, args.output)
        return 0
    if args.command == "archive-round":
        archive_round_sources(args.plan, args.plan_sha256)
        return 0
    return run_round(args.plan, args.plan_sha256, args.output, args.launch_go_sha256)


if __name__ == "__main__":
    raise SystemExit(main())
