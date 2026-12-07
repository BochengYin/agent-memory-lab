"""Exact non-execution witness for VibeMemBench source row #44, native slot #46."""

from hashlib import sha256

from tools.memory_rule_search.loop import parse_json

from .vibe_source_26_hold import ABSENT, MANIFEST_SHA, SCHEMA, _require


POSITION = 44
SLOT_INDEX = 45
RECORD_NAME = "vibe-source-00044-unavailable.json"
INSTANCE = "allegro__marathon-consul-109"
ARM = f"vibemembench/{INSTANCE}/seed"
QUALIFICATION = f"preflight/runtime-qualification-011/{INSTANCE}"
PROBE = "preflight/engineering-go-source109-001/exact-public-field-association-001"
CAMPAIGN_REQUEST = "campaign-008/request.json"
CAMPAIGN_TERMINAL = "campaign-008/closed.json"
CAMPAIGN_WAIT = "campaign-008-os-wait.json"
STOP_AUDIT = "preflight/campaign-008-stopped-audit-001/closed.json"
EVIDENCE = {
    "native-001/vibe-source-00026-unavailable.json": "c6116fc0ffa32e52cbfc9a148368712780dcc6392964c647c1d7ce000a498239",
    "native-001/vibe-source-00030-unavailable.json": "f1f93e9524e6210284ffaabdf739016eab3f1bf118f52d86391fbcde354e2378",
    "native-001/vibe-source-00038-unavailable.json": "4850342c3d1c34f89e9d89f362a26f50c303ce4c00db418b5dac91b6fd1d988d",
    CAMPAIGN_REQUEST: "e099a4f7038b388479ddfd2da4a989ca7bb7413e545d195289f8ed5aa0bb9fea",
    CAMPAIGN_TERMINAL: "9e0f37b67ca1829e85778d36daf8faec773e7ff0777d912e6d50b7534249b95f",
    CAMPAIGN_WAIT: "eb3c3e138011ba32d659591b422a92618ca0669e8b8adc0cc0e225b053f27dce",
    STOP_AUDIT: "66be5e07080cdfad3770c2aa60d2176bb9266a90a33ba71e47b16adf3f09a55a",
    f"{QUALIFICATION}/qualification.json": "45e220531448d4076924a163fb51ad6898f7862522f3e318f16087ff6b248c74",
    f"{QUALIFICATION}/base/receipt.json": "ee9dfcd97dc4cca7bf9b5ac22eb8e46f1b4e9711aa00c64b8a9d315e90835098",
    f"{QUALIFICATION}/reference/receipt.json": "3ee1c8672e63d6d9ceb3ab34f2c70bb037628ee55fe486551c695af105b04845",
    f"{PROBE}/request.json": "29f9a16118de455cd5ff39400e70ed3cf3db5dc263a940a76916594518fdc0b9",
    f"{PROBE}/closure.json": "9c71a9f04daed8b0390991e809659bfff1591b6cdc55d43f4161a2f560af70ba",
    f"{PROBE}/exact-field-evidence.json": "314448508e0f858634aeb0fc457f001363b7727d4482725b0757755524a594fd",
    f"{PROBE}/availability-verdict-001.json": "eaaa8edbef09cf496e13139055ec951b79a28fbb056c964452e59c2a732c6ed4",
}


def _load(root):
    documents = {}
    for relative, expected in EVIDENCE.items():
        path = root / relative
        _require(path.resolve() == path and path.is_file() and path.stat().st_size <= 1024 * 1024,
                 "ordinary bounded source #44 evidence required")
        raw = path.read_bytes()
        _require(sha256(raw).hexdigest() == expected, "source #44 evidence commitment differs")
        documents[relative] = parse_json(raw)
    return documents


def _verify_frontier(data, ledger):
    request, closed, wait, stop = (data[path] for path in (CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT, STOP_AUDIT))
    _require(stop["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and stop["campaign_terminal_metadata"] == closed and stop["controller_os_wait"] == wait
             and stop["controller_pid_absent"] is True and stop["independent_docker_query"] == ABSENT
             and stop["frontier_authorization_exists"] is stop["frontier_native_request_exists"]
             is stop["credit_stop_receipt_exists"] is False
             and request["schema"] == closed["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == closed["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == closed["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == str(ledger) and request["planned_arms"] == 2627
             and request["previously_closed_arms"] == closed["prev_closed_arms"] == 40
             and request["previously_accounted_schedule_arms"] == closed["prev_accounted_schedule_arms"] == 43
             and closed["instance_id"] == INSTANCE and closed["position"] == POSITION
             and closed["closed_arms"] == 42 and closed["accounted_schedule_arms"] == SLOT_INDEX
             and closed["pending_arm"] is None and closed["phase"] == "environment"
             and closed["status"] == "execution_fault" and wait["pid"] == request["pid"]
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["closed_sha256"] == EVIDENCE[CAMPAIGN_TERMINAL]
             and wait["request_sha256"] == EVIDENCE[CAMPAIGN_REQUEST],
             "source #44 lacks the real stopped pre-dispatch and exact absence audit")


def _verify_environment(data, row):
    qual_path = f"{QUALIFICATION}/qualification.json"
    request_path, closure_path, field_path, verdict_path = (f"{PROBE}/{name}" for name in (
        "request.json", "closure.json", "exact-field-evidence.json", "availability-verdict-001.json"))
    qual, request, closure, fields, verdict = (data[path] for path in (qual_path, request_path, closure_path, field_path, verdict_path))
    spec = qual["binding"]
    _require(qual["instance_id"] == request["instance_id"] == closure["instance_id"] == verdict["instance_id"] == INSTANCE
             and request["position"] == closure["position"] == verdict["position"] == POSITION
             and spec["base_commit"] == row["base_commit"] and spec["repository"] == row["repository"]
             and spec == request["evaluator_binding"] and request["stock_receipt_sha256"] == EVIDENCE[qual_path]
             and qual["verified"] is qual["provider_called"] is False and qual["owned_absence"] == ABSENT
             and qual["base_target"] is None and qual["reference_target"] is True
             and qual["baseline_regression"] is qual["reference_regression"] is True,
             "source #44 lacks the exact unknown baseline and passing named reference qualification")
    for mode, target, exit_code in (("base", None, 2), ("reference", True, 1)):
        path = f"{QUALIFICATION}/{mode}/receipt.json"
        control = data[path]
        target_counts, regressions = control["target_counts"], control["regression_counts"]
        _require(request["stock_controls_sha256"][mode] == qual[f"{mode}_sha256"] == EVIDENCE[path]
                 and control["mode"] == mode and control["instance_id"] == INSTANCE
                 and control["base_commit"] == row["base_commit"] and control["platform_image"] == spec["platform_image"]
                 and control["local_platform_config_id"] == qual["image_id"]
                 and control["official_command_sha256"] == spec["command_sha256"] and control["official_parser"] == spec["parser"]
                 and control["owned_absence_verified"] is True and control["provider_called"] is False
                 and control["test_execution_witness"] is True and control["test_exit_code"] == exit_code
                 and control["target"] is target and control["regression"] is True and control["official_passed_match"] is False
                 and target_counts["expected"] == 30 and target_counts["failed"] == 0
                 and target_counts["passed"] == (30 if target else 0) and target_counts["unknown"] == (0 if target else 30)
                 and regressions["expected"] == regressions["passed"] == 119
                 and regressions["failed"] == regressions["unknown"] == 0,
                 "source #44 stock evidence or its exit and named outcome distinctions differ")
    absence = closure["independent_owned_absence"]["base"]
    cues = list(fields["compiler_exact_allowlist_counts"].values())
    unassociated = sum(counts["unknown_Port_diagnostic_without_exact_public_type"] for counts in cues)
    context_bound = sum(counts["exact_qualified_unknown_Port_in_apps_HealthCheck"]
                        + counts["exact_unqualified_HealthCheck_under_explicit_public_apps_package_context"] for counts in cues)
    _require(request["score_mutation"] is False and request["provider_calls"] == request["downloads"] == 0
             and closure["provider_calls"] == closure["downloads"] == closure["shared_source_edits"] == closure["child_os_wait_exit"] == 0
             and closure["status"] == "SAME_IMAGE_FROZEN_GO_BASE_FIELD_PROBE_CLOSED" and absence["absent"] is True
             and absence["name_exit"] == absence["name_matches"] == absence["owner_exit"] == absence["owner_matches"] == 0
             and closure["artifacts"]["request.json"] == EVIDENCE[request_path]
             and closure["artifacts"]["exact-field-evidence.json"] == EVIDENCE[field_path]
             and fields["official_golang_test_command_unmodified"] is fields["no_raw_compiler_line_or_private_body_retained"] is True
             and fields["private_paths_or_test_names_emitted"] is False
             and verdict["status"] == "BASELINE_NAMED_T_UNAVAILABLE_EXACT_FIELD_TYPE_LINK_UNCONFIRMED"
             and verdict["applies_to_this_exact_fixture_only"] is True
             and verdict["exact_probe_closure_sha256"] == EVIDENCE[closure_path]
             and verdict["exact_probe_aggregate_sha256"] == EVIDENCE[field_path]
             and verdict["model_calls"] == verdict["downloads"] == verdict["source_changes"] == 0
             and verdict["specific_runner_correction_or_calibration_justified_by_this_evidence"] is False
             and verdict["exact_unknown_Port_compiler_count"] == unassociated == 3
             and verdict["exact_qualified_or_context_bound_apps_HealthCheck_match_count"] == context_bound == 0
             and verdict["baseline"] == {"R_pass": 119, "T": "UNKNOWN", "expected_T": 30, "test_command_exit": 2}
             and verdict["reference"] == {"named_R_pass": 119, "named_T_pass": 30, "official_pass_set_match": False,
                                          "other_named_fail": 1, "test_command_exit": 1},
             "source #44 exact field probe does not justify a causal attribution or baseline reclassification")
    return qual, spec


def verified_record(manifest, manifest_sha, ledger):
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and ledger.parent.name == "vibemembench-online-20261124-001",
             "source #44 hold requires the active Vibe manifest and canonical ledger")
    row = manifest["rows"][POSITION - 1]
    _require(row["position"] == POSITION and row["phase"] == "history_source"
             and row["instance_id"] == INSTANCE and len(row["arms"]) == 1
             and row["arms"][0]["arm_id"] == ARM and row["arms"][0]["condition"] == "ACQUIRE_FRESH_HISTORY"
             and sum(len(old["arms"]) for old in manifest["rows"][:POSITION - 1]) == SLOT_INDEX,
             "source #44 is not at its exact source-only schedule slot #46")
    data = _load(ledger.parent)
    _verify_frontier(data, ledger)
    qual, spec = _verify_environment(data, row)
    return {"schema": SCHEMA, "benchmark": "vibemembench", "manifest_sha256": MANIFEST_SHA,
            "position": POSITION, "native_slot": SLOT_INDEX + 1, "arm_id": ARM, "instance_id": INSTANCE,
            "base_commit": row["base_commit"], "image_id": qual["image_id"], "evaluator_spec_sha256": spec["evaluator_spec_sha256"],
            "status": "not_executed_environment_unavailable", "reason": "go_build_named_target_unknown_field_type_unconfirmed",
            "provider_calls": 0, "formal_dispatch_authorized": False, "bank_write": False,
            "evidence_sha256": EVIDENCE.copy()}
