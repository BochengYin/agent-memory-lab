"""Exact environment non-execution for Vibe source #99, native slot #102."""

from hashlib import sha256
from pathlib import Path
import re

from tools.memory_rule_search.loop import parse_json

from .vibe_source_26_hold import ABSENT, MANIFEST_SHA, SCHEMA, _require
from .vibe_source_95_evaluator_timeout import PRIOR_HOLD_INDICES, PRIOR_HOLDS, _resource_paths
from .vibe_source_97_partial_score import PRIOR_STOPS as PREVIOUS_STOPS


POSITION = 99
SLOT_INDEX = 101
RECORD_NAME = "vibe-source-00099-unavailable.json"
INSTANCE = "jlongster__prettier-396"
ARM = f"vibemembench/{INSTANCE}/seed"
BASE = "9a71a907e57052180f5b3c57a832d38a7b282504"
IMAGE = "sha256:64787612ff7895c45c7cf012c870a9bbb7d2fe120dd031a38f00184ed04921c0"
COMMAND = "cfaacb3723965234c533f41cd3d5792a9c3f7d53cb58d256fcbe6f0fa4a0224d"
REASON = "vibe_evaluation_timeout"
ORIGINAL = f"preflight/runtime-qualification-037/{INSTANCE}"
QUALIFICATION = f"preflight/runtime-qualification-039/{INSTANCE}"
STOCK_ENGINEERING = "preflight/engineering-stock-position99-001"
CAMPAIGN_REQUEST = "campaign-025/request.json"
CAMPAIGN_TERMINAL = "campaign-025/closed.json"
CAMPAIGN_WAIT = "campaign-025-os-wait.json"
CAMPAIGN_IMAGE = "campaign-025/task-00099/image.json"
STOP_AUDIT = "preflight/campaign-025-stopped-audit-001/closed.json"
PREDECESSOR_INSTANCE = "jlongster__prettier-384"
PREDECESSOR = "native-001/arm-00101"
PREDECESSOR_Q = f"preflight/runtime-qualification-039/{PREDECESSOR_INSTANCE}"
PREDECESSOR_RESULT = f"{PREDECESSOR}/result.json"
PREDECESSOR_EVAL = f"{PREDECESSOR}/evaluation/receipt.json"
STOCK_PIN = "52dc273827c0d78b543f801864c02869e6a46eb349ccf41b408dc830a863979d"
BASE_PIN = "ee86c5eb163d0939422a030a2b3490dd2fbcd9f90c0ce3719b6061e932911ea8"
REFERENCE_PIN = "afc92cd0d2723836e5c4b29969ef73d89d6846a48a87c77ada4922bc3a73746c"
PROOF_ROOTS = {
    CAMPAIGN_REQUEST: "ca9411b4bef51361bf1f6bf90c8a7ab490c8fcc8f1fbc3ce36105e6381334c35",
    CAMPAIGN_TERMINAL: "6ba09ba8ee13fe4884846e4d3c2fac65ccfc29c05b36baa66849d2a5c448a31b",
    CAMPAIGN_WAIT: "860c8478cee7b99954eaec8b697302d3035cf907dd3fcf62419339eb60578006",
    CAMPAIGN_IMAGE: "9ad44d617ccabcf0b1942009d3469eae899ec63000c37d01ed21e42d096f4138",
    STOP_AUDIT: "7db1631af2d4ac2aa1e6e3adb8b15d0193b08b216d8c4249ad37b67c1b4f60fe",
    f"{STOCK_ENGINEERING}/typed-control-disposition.json": "66d892c766f09b31073eec9bb2dc332dc9943881b539f822e3c29d5d1985d5c3",
    f"{STOCK_ENGINEERING}/closed.json": "1363e99c69af71b278914b644d91f8e8319b0bfcab450e3abf344098555c490b",
    f"{STOCK_ENGINEERING}/outer-os-wait.json": "2334d26270b49243d44c54d193182fa75b22f793ac19e5b85df45e67bd284d86",
    f"{ORIGINAL}/qualification.json": STOCK_PIN,
    f"{QUALIFICATION}/qualification.json": STOCK_PIN,
    PREDECESSOR_RESULT: "082b63977cf78367bb0cbed92b3a6554d99435f349f095343b10e0e1714ce6d3",
}
CARRIED_PINS = {
    "qualification.json": STOCK_PIN,
    "checkout-request.json": "db168262cd87ea1a994c762e18e2ae188ee3eb4972e3432c794375b722b5ce3c",
    "checkout.json": "6a45e52b7b60ee3b89b2cad2caf2cf47291c3016b6ae295c76c506513a030836",
    "base/receipt.json": BASE_PIN,
    "base/container-request.json": "d1ad14d682c3283bbf86bb3a682190b31a10753bfc64a082c3d5c4d18b1efb66",
    "base/container-cleanup.json": "8ea704ab3982fec5529f121c2e2bf4069a1e862d85933d33a5b21e2c78b9b93b",
    "reference/receipt.json": REFERENCE_PIN,
    "reference/container-request.json": "6a19eb0cd4a9b24cfd84e2b2f15d79247f8de1478646d144bb11cf4fc261f0e6",
    "reference/container-cleanup.json": "f5de65a9c8bdc348bb86197ee9f84b4f4d169a9ad1626d46c63f913b7a1209d0",
}
PRIOR_STOPS = {
    **PREVIOUS_STOPS,
    "native-001/vibe-source-00097-protected-partial-score.json": "6e3ccd6495147e406e6076dca4f5aa37374229ea0fd392342160f360bc12cf60",
}
STOCK_RESOURCES = _resource_paths(QUALIFICATION, "unused")[:3]
PREDECESSOR_RESOURCES = _resource_paths(PREDECESSOR_Q, PREDECESSOR)


def _read(root, relative, pin):
    path = root / relative
    _require(path.is_relative_to(root) and ".." not in path.parts and path.resolve() == path
             and path.is_file() and path.stat().st_size <= 1024 * 1024, "ordinary bounded source #99 evidence required")
    raw = path.read_bytes()
    _require(sha256(raw).hexdigest() == pin, "source #99 evidence commitment differs")
    data = parse_json(raw)
    _require(type(data) is dict, "source #99 evidence is not an object")
    return data


def _pass(count):
    return {"passed": count, "failed": 0, "unknown": 0, "expected": count,
            "duplicate_expected_names": 0, "verdict": "PASS"}


def _verify_frontier(data, ledger):
    request, terminal, wait, audit, image = (data[path] for path in (
        CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT, STOP_AUDIT, CAMPAIGN_IMAGE))
    _require(request["schema"] == terminal["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == terminal["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == terminal["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == str(ledger) and request["planned_arms"] == 2627
             and request["qualification_directory"] == str((ledger.parent / QUALIFICATION).parent)
             and request["previously_closed_arms"] == terminal["prev_closed_arms"] == 94
             and request["previously_accounted_schedule_arms"] == terminal["prev_accounted_schedule_arms"] == SLOT_INDEX - 1
             and terminal["closed_arms"] == 95 and terminal["accounted_schedule_arms"] == SLOT_INDEX
             and terminal["instance_id"] == INSTANCE and terminal["position"] == POSITION and terminal["pending_arm"] is None
             and terminal["phase"] == "environment" and terminal["status"] == "execution_fault"
             and wait["schema"] == "personal-memory/campaign-os-wait/v1" and wait["pid"] == request["pid"] == 72326
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["request_sha256"] == PROOF_ROOTS[CAMPAIGN_REQUEST] and wait["closed_sha256"] == PROOF_ROOTS[CAMPAIGN_TERMINAL]
             and audit["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and audit["campaign_terminal_metadata"] == terminal and audit["controller_os_wait"] == wait
             and audit["controller_exec_session_id_reported_by_owner"] == 52728
             and audit["controller_pid_absent"] is True and audit["controller_ps_exit_code"] == 1
             and audit["frontier_authorization_exists"] is audit["frontier_native_request_exists"]
             is audit["shared_credit_stop_receipt_exists"] is False
             and audit["first_unstarted_position"] == POSITION and audit["first_unstarted_slot"] == SLOT_INDEX + 1
             and audit["provider_calls"] == audit["container_creations"] == 0
             and audit["preserved_protected_attempted_receipts"] == len(PRIOR_STOPS)
             and audit["preserved_unstarted_hold_receipt_count"] == len(PRIOR_HOLDS)
             and audit["frontier_environment"] == {"state": "stock_refusal", "position": POSITION, "slot": SLOT_INDEX + 1,
                 "instance_id": INSTANCE, "qualification_sha256": STOCK_PIN,
                 "baseline_evaluation_reason": REASON, "formal_base_target": None, "formal_base_regression": None,
                 "reference_counts": {"T_passed": 1, "R_passed": 669}}
             and image["schema"] == "personal-memory/external-history-image-provision/v1"
             and image["instance_id"] == INSTANCE and image["image_id"] == IMAGE and image["cached_before"] is True
             and image["pull_exit"] is None and image["provider_called"] is False and image["status"] == "verified",
             "source #99 real pre-dispatch environment stop, process wait, or image differs")


def _verify_stock(data, row):
    qualification = data[f"{QUALIFICATION}/qualification.json"]
    base, reference = (data[f"{QUALIFICATION}/{mode}/receipt.json"] for mode in ("base", "reference"))
    typed, closed, outer, child, request = (data[f"{STOCK_ENGINEERING}/{name}.json"] for name in (
        "typed-control-disposition", "closed", "outer-os-wait", "child-os-wait", "request"))
    binding = qualification["binding"]
    _require(qualification["schema"] == "personal-memory/external-history-local-qualification/v1"
             and qualification["instance_id"] == binding["instance_id"] == typed["instance_id"] == request["instance_id"] == INSTANCE
             and binding == request["binding"] and binding["repository"] == row["repository"] and binding["base_commit"] == BASE
             and binding["platform_image"] == data[CAMPAIGN_IMAGE]["platform_image"] and qualification["image_id"] == IMAGE
             and binding["command_sha256"] == COMMAND and binding["parser"] == "parse_log_js_4"
             and request["manifest_sha256"] == MANIFEST_SHA and request["public_question_sha256"] == row["public_question_sha256"]
             and request["native_slot"] == typed["slot"] == SLOT_INDEX + 1 and request["arm_id"] == ARM
             and qualification["verified"] is qualification["provider_called"] is typed["stock_qualification_verified"] is False
             and qualification["owned_absence"] == ABSENT and qualification["base_sha256"] == BASE_PIN
             and qualification["reference_sha256"] == REFERENCE_PIN
             and qualification["base_target"] is qualification["baseline_regression"] is typed["base_T"] is typed["base_R"] is None
             and qualification["reference_target"] is qualification["reference_regression"] is True
             and typed["schema"] == "personal-memory/vibe-stock-typed-control-disposition/v1"
             and typed["stock_status"] == "unqualified_baseline_evaluation_timeout" and typed["base_evaluation_reason"] == REASON
             and typed["base_actual_test_exit_and_witness_available"] is typed["cause_beyond_evaluator_timeout_inferred"] is False
             and typed["wrapper_normal_scored_metadata_check_encountered_typed_timeout_receipt"] is True
             and typed["wrapper_comparison_error_category"] == "KeyError"
             and typed["provider_calls"] == typed["docker_calls"] == closed["provider_calls"] == request["provider_calls"] == 0
             and typed["dispatch_authorized"] is closed["dispatch_authorized"] is request["dispatch_authorized"] is False
             and request["registered_native"] is outer["registered_native"] is False
             and outer["closed_sha256"] == PROOF_ROOTS[f"{STOCK_ENGINEERING}/closed.json"]
             and request["pid"] == closed["actual_child_pid"] == outer["child_pid"] == child["pid"] == 50690
             and child["exit"] == outer["observed_wait_returncode"] == closed["actual_child_wait_exit"]
             == typed["actual_child_os_wait"] == typed["actual_observer_os_wait"] == 2,
             "source #99 original qualification, typed interpretation, or stock wait differs")
    for label, receipt in (("base", base), ("reference", reference)):
        _require(receipt["mode"] == label and receipt["instance_id"] == INSTANCE and receipt["base_commit"] == BASE
                 and receipt["local_platform_config_id"] == IMAGE and receipt["platform_image"] == binding["platform_image"]
                 and receipt["owned_absence_verified"] is True and receipt["provider_called"] is False,
                 "source #99 stock receipt identity or owned closure differs")
    _require(base["reason"] == REASON and base["target"] is base["regression"] is None
             and not any(field in base for field in ("test_exit_code", "test_execution_witness", "target_counts",
                                                     "regression_counts", "test_stdout_sha256", "test_stderr_sha256"))
             and reference["target"] is reference["regression"] is reference["test_execution_witness"] is True
             and reference["test_exit_code"] == 0 and reference["official_parser"] == binding["parser"]
             and reference["official_command_sha256"] == COMMAND
             and reference["target_counts"] == typed["reference_T"] == _pass(1)
             and reference["regression_counts"] == typed["reference_R"] == _pass(669),
             "source #99 baseline timeout or fully parsed passing reference differs")
    return qualification


def _resources(data, instance, qualification_path, paths):
    qualification = data[f"{qualification_path}/qualification.json"]
    binding = qualification["binding"]
    rows = []
    empty = {"exit_code": 0, "matched_count": 0}
    for scope, registration_path, cleanup_path in paths:
        registration, cleanup = data[registration_path], data[cleanup_path]
        name, owner = registration["name"], registration["token"]
        _require(registration["instance_id"] == instance and registration["base_commit"] == binding["base_commit"]
                 and registration["platform_image"] == binding["platform_image"] and registration["network"] == "none"
                 and re.fullmatch(r"aml-vibe-[0-9a-f]{32}", name) and re.fullmatch(r"[0-9a-f]{32}", owner)
                 and cleanup["name"] == name and cleanup["absent"] is True,
                 "source #99 exact registered Docker resource scope differs")
        rows.append({"scope": scope, "instance_id": instance, "name": name, "owner_token": owner,
                     "exact_name": empty, "exact_owner_label": empty})
    _require(qualification["names"] == [entry["name"] for entry in rows[:3]], "source #99 control registration roster differs")
    return rows


def _verify_independence(data):
    audit, typed, closed = (data[path] for path in (
        STOP_AUDIT, f"{STOCK_ENGINEERING}/typed-control-disposition.json", f"{STOCK_ENGINEERING}/closed.json"))
    stock = _resources(data, INSTANCE, QUALIFICATION, STOCK_RESOURCES)
    previous = _resources(data, PREDECESSOR_INSTANCE, PREDECESSOR_Q, PREDECESSOR_RESOURCES)
    stock_receipts = [dict(name=resource["name"], registration_sha256=CARRIED_PINS[registration.removeprefix(QUALIFICATION + "/")],
                           cleanup_sha256=CARRIED_PINS[cleanup.removeprefix(QUALIFICATION + "/")], inner_cleanup_recorded_absent=True,
                           exact_name={**resource["exact_name"], "stderr_empty": True},
                           exact_owner_label={**resource["exact_owner_label"], "stderr_empty": True})
                      for resource, (_, registration, cleanup) in zip(stock, STOCK_RESOURCES, strict=True)]
    combined = [*previous[:3], *stock, *previous[3:]]
    _require(closed["independent_exact_owned_absence_verified"] is typed["independent_registered_container_absence"] is True
             and closed["exact_registered_resources"] == stock_receipts and typed["exact_registered_control_count"] == 3
             and len({item["name"] for item in combined}) == len({item["owner_token"] for item in combined}) == 8
             and audit["independent_docker_query"] == {"status": "absent", "registered_count": 8,
                                                       "exact_query_count": 16, "resources": combined},
             "source #99 historical stock or fresh exact independent owned absence differs")
    result, evaluation = data[PREDECESSOR_RESULT], data[PREDECESSOR_EVAL]
    score = {"T": True, "R": True, "position": 98, "slot": 101, "instance_id": PREDECESSOR_INSTANCE,
             "delivery": {"implementation": 0, "review": 0}, "wrote_card": True,
             "bank_entry_sha256": "5002e9a4766c4ecbaa0de873464bb296885bf7eef0e27bedf24335f82cfde70c",
             "target_counts": _pass(1), "regression_counts": _pass(668)}
    _require(audit["new_scores"] == [score] and result["arm_id"] == f"vibemembench/{PREDECESSOR_INSTANCE}/seed"
             and result["stop"] is result["selected_card"] is None and result["received_cards"] == {"implementation": [], "review": []}
             and result["formal"]["receipt_sha256"] == audit["evidence_sha256"][PREDECESSOR_EVAL]
             and result["formal"]["target"] is result["formal"]["regression"] is evaluation["target"] is evaluation["regression"] is True
             and evaluation["target_counts"] == score["target_counts"] and evaluation["regression_counts"] == score["regression_counts"]
             and result["admission"]["status"] == "admitted" and result["capture_unchanged"] is True
             and result["admission"]["card_sha256"] == result["written_card"]["card_sha256"] == score["bank_entry_sha256"],
             "source #99 predecessor exact V98 outcome or admitted card provenance differs")


def verified_record(manifest, manifest_sha, ledger):
    """Reproduce the administrative hold from immutable exact receipts without dispatch."""
    ledger = Path(ledger).absolute()
    root = ledger.parent
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and root.name == "vibemembench-online-20261124-001"
             and ledger.resolve() == ledger, "source #99 hold requires the exact Vibe manifest and canonical ledger")
    slots = [(row, arm) for row in manifest["rows"] for arm in row["arms"]]
    row, arm = slots[SLOT_INDEX]
    _require(row["position"] == POSITION and row["instance_id"] == INSTANCE and row["phase"] == "history_source"
             and row["repository"] == "jlongster/prettier" and row["base_commit"] == BASE and len(row["arms"]) == 1
             and arm["arm_id"] == ARM and arm["condition"] == "ACQUIRE_FRESH_HISTORY"
             and slots[SLOT_INDEX - 1][0]["instance_id"] == PREDECESSOR_INSTANCE
             and slots[SLOT_INDEX + 1][0]["position"] == POSITION + 1,
             "source #99 hold is outside its exact source-only schedule slot")
    data = {path: _read(root, path, pin) for path, pin in PROOF_ROOTS.items()}
    audit_pins = data[STOP_AUDIT]["evidence_sha256"]
    for path, pin in {**PRIOR_HOLDS, **PRIOR_STOPS}.items():
        _require(audit_pins.get(path) == pin, "source #99 prior immutable hold or disposition pin differs")
        _read(root, path, pin)
    for name, pin in CARRIED_PINS.items():
        first, carried = f"{ORIGINAL}/{name}", f"{QUALIFICATION}/{name}"
        data[carried] = _read(root, carried, pin)
        _read(root, first, pin)
        _require(audit_pins.get(carried) == pin, "source #99 replayed q039 stock file pin differs")
    typed = data[f"{STOCK_ENGINEERING}/typed-control-disposition.json"]
    for name in ("request.json", "child-os-wait.json", "closed.json", "outer-os-wait.json"):
        path = f"{STOCK_ENGINEERING}/{name}"
        pin = typed["artifact_sha256"][f"engineering-stock-position99-001/{name}"]
        if path in PROOF_ROOTS:
            _require(PROOF_ROOTS[path] == pin, "source #99 stock closure receipt binding differs")
        else:
            data[path] = _read(root, path, pin)
    for name in ("qualification.json", "base/receipt.json", "reference/receipt.json"):
        _require(typed["artifact_sha256"][f"runtime-qualification-037/{INSTANCE}/{name}"] == CARRIED_PINS[name],
                 "source #99 original stock qualification receipt binding differs")
    preserved = [f"{PREDECESSOR_Q}/qualification.json", PREDECESSOR_EVAL]
    preserved.extend(path for _, registration, cleanup in PREDECESSOR_RESOURCES for path in (registration, cleanup))
    for path in preserved:
        data[path] = _read(root, path, audit_pins[path])
    _require(all(audit_pins[path] == PROOF_ROOTS[path] for path in (CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT,
                                                                   PREDECESSOR_RESULT)),
             "source #99 independent campaign anchor differs")
    _verify_frontier(data, ledger)
    qualification = _verify_stock(data, row)
    _verify_independence(data)
    return {"schema": SCHEMA, "benchmark": "vibemembench", "manifest_sha256": MANIFEST_SHA,
            "position": POSITION, "native_slot": SLOT_INDEX + 1, "arm_id": ARM, "instance_id": INSTANCE,
            "base_commit": BASE, "image_id": IMAGE, "evaluator_spec_sha256": qualification["binding"]["evaluator_spec_sha256"],
            "status": "not_executed_environment_unavailable", "reason": "stock_baseline_evaluator_timeout_no_target_witness",
            "target": None, "regression": None, "provider_calls": 0, "formal_dispatch_authorized": False,
            "bank_write": False, "evidence_sha256": PROOF_ROOTS.copy()}
