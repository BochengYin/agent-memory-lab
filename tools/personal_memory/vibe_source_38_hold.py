"""Exact non-execution witness for VibeMemBench source row #38, native slot #40."""

from hashlib import sha256

from tools.memory_rule_search.loop import parse_json

from .vibe_source_26_hold import ABSENT, MANIFEST_SHA, RECORD_NAME as FIRST_RECORD, SCHEMA, _require
from .vibe_source_30_hold import PRIOR_RECORD_SHA, RECORD_NAME as SECOND_RECORD


POSITION = 38
SLOT_INDEX = 39
RECORD_NAME = "vibe-source-00038-unavailable.json"
INSTANCE = "sanctuary-js__sanctuary-206"
ARM = f"vibemembench/{INSTANCE}/seed"
QUALIFICATION = f"preflight/runtime-qualification-009/{INSTANCE}"
ENGINEERING = "preflight/engineering-load-source206-001"
ASSOCIATION = f"{ENGINEERING}/public-association-001"
CAMPAIGN_REQUEST = "campaign-006/request.json"
CAMPAIGN_TERMINAL = "campaign-006/closed.json"
CAMPAIGN_WAIT = "campaign-006-os-wait.json"
STOP_AUDIT = "preflight/campaign-006-stopped-audit-001/closed.json"
EVIDENCE = {
    f"native-001/{FIRST_RECORD}": PRIOR_RECORD_SHA,
    f"native-001/{SECOND_RECORD}": "f1f93e9524e6210284ffaabdf739016eab3f1bf118f52d86391fbcde354e2378",
    CAMPAIGN_REQUEST: "17933a10fb9b7a73d05d120aebc0756958e56e0b74f33056716ac8f45eee9b79",
    CAMPAIGN_TERMINAL: "d7e287a903e7b91c013d6ed8f82850328761e9cc558fde0516a6a565516e0cb7",
    CAMPAIGN_WAIT: "96a740590ee9fc8452e83435beabb3c559bcbc2b5f4262467e54403bc833feca",
    STOP_AUDIT: "d3f834201380331af3f03632da2a5c3000953e21c27087dcfec2a393c6747432",
    f"{QUALIFICATION}/qualification.json": "6df5735cf4e731f227c9120da46075930683f6fd415a7e5fbf402142e0c6ca03",
    f"{QUALIFICATION}/base/receipt.json": "b36aa135ffc1b87f6bacec0e4ef63d8287991303dfbac212be8495a54068944e",
    f"{QUALIFICATION}/reference/receipt.json": "2f16b18f2a17aa69f559810585a54551a6113b92fa78d451537d99dd5f4c6845",
    f"{ENGINEERING}/request.json": "45c28845e8beb8d30f18fc47473b69256f43f8e84f28eb5cb1dc03f97934598a",
    f"{ENGINEERING}/closure.json": "d32315973f99ecf90fabd8fff15130dc6a5276e9287eaf37fe085edc98bf7938",
    f"{ENGINEERING}/structural-evidence.json": "f35a30970abd4e0d97e8be65a8ffc967552ebf4124844cbbf88ce4a396fb2a00",
    f"{ASSOCIATION}/closure.json": "40c6a8e11849689fd5d5540eaeb9e396e521f0421586f339876a0f65829dec42",
    f"{ASSOCIATION}/public-api-association-verdict-001.json": "72709c2cba3426b429cf692ac79a6705bbc8bd56071ff0dc23d622af1cd206e2",
}


def _load_evidence(root):
    documents = {}
    for relative, expected in EVIDENCE.items():
        path = root / relative
        _require(path.resolve() == path and path.is_file() and path.stat().st_size <= 1024 * 1024,
                 "ordinary bounded source #38 evidence required")
        raw = path.read_bytes()
        _require(sha256(raw).hexdigest() == expected, "source #38 evidence commitment differs")
        documents[relative] = parse_json(raw)
    return documents


def _verify_frontier(artifacts, ledger):
    request, terminal, wait, stop = (artifacts[path] for path in (CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT, STOP_AUDIT))
    _require(stop["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and stop["campaign_terminal_metadata"] == terminal and stop["controller_os_wait"] == wait
             and stop["controller_pid_absent"] is True and stop["independent_docker_query"] == ABSENT
             and stop["frontier_authorization_exists"] is stop["frontier_native_request_exists"]
             is stop["credit_stop_receipt_exists"] is False
             and request["schema"] == terminal["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == terminal["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == terminal["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == str(ledger) and request["planned_arms"] == 2627
             and request["previously_closed_arms"] == terminal["prev_closed_arms"] == 28
             and request["previously_accounted_schedule_arms"] == terminal["prev_accounted_schedule_arms"] == 30
             and terminal["instance_id"] == INSTANCE and terminal["position"] == POSITION
             and terminal["closed_arms"] == 37 and terminal["accounted_schedule_arms"] == SLOT_INDEX
             and terminal["pending_arm"] is None and terminal["phase"] == "environment"
             and terminal["status"] == "execution_fault" and wait["pid"] == request["pid"]
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["closed_sha256"] == EVIDENCE[CAMPAIGN_TERMINAL]
             and wait["request_sha256"] == EVIDENCE[CAMPAIGN_REQUEST],
             "source #38 lacks the real stopped pre-dispatch and exact absence audit")


def _verify_environment(artifacts, row):
    request_path = f"{ENGINEERING}/request.json"
    structural_path = f"{ENGINEERING}/structural-evidence.json"
    request = artifacts[request_path]
    structural = artifacts[structural_path]
    qualified = artifacts[f"{QUALIFICATION}/qualification.json"]
    spec = qualified["binding"]
    _require(qualified["instance_id"] == request["instance_id"] == INSTANCE and request["position"] == POSITION
             and request["same_exact_evaluator_binding"] == spec and spec["base_commit"] == row["base_commit"]
             and spec["repository"] == row["repository"] and request["network"] == "none"
             and request["provider_calls"] == request["new_downloads"] == 0 and request["scoring_code_unchanged"] is True
             and qualified["verified"] is qualified["provider_called"] is False and qualified["owned_absence"] == ABSENT
             and qualified["base_target"] is qualified["baseline_regression"] is qualified["reference_regression"] is None
             and qualified["reference_target"] is True
             and request["stock_qualification_sha256"] == EVIDENCE[f"{QUALIFICATION}/qualification.json"],
             "source #38 baseline is unqualified with its exact independently closed environment")
    for mode, target, exit_code in (("base", None, 1), ("reference", True, 0)):
        path = f"{QUALIFICATION}/{mode}/receipt.json"
        control = artifacts[path]
        counts = control["target_counts"]
        _require(request[f"stock_{mode}_sha256"] == qualified[f"{mode}_sha256"] == EVIDENCE[path]
                 and control["mode"] == mode and control["instance_id"] == INSTANCE
                 and control["base_commit"] == row["base_commit"] and control["platform_image"] == spec["platform_image"]
                 and control["local_platform_config_id"] == qualified["image_id"]
                 and control["official_command_sha256"] == spec["command_sha256"] and control["official_parser"] == spec["parser"]
                 and control["owned_absence_verified"] is True and control["provider_called"] is False
                 and control["test_execution_witness"] is True and control["test_exit_code"] == exit_code
                 and control["target"] is target and control["regression"] is None and control["regression_counts"]["expected"] == 0
                 and counts["expected"] == 206 and counts["failed"] == 0
                 and counts["passed"] == (206 if target else 0) and counts["unknown"] == (0 if target else 206),
                 "source #38 stock controls differ from the unknown baseline and passing reference")
    original = artifacts[f"{ENGINEERING}/closure.json"]
    association_path = f"{ASSOCIATION}/closure.json"
    for receipt in (original, artifacts[association_path]):
        absence = receipt["independent_owned_absence"]
        _require(receipt["instance_id"] == INSTANCE and receipt["position"] == POSITION
                 and receipt["provider_calls"] == receipt["downloads"] == receipt["shared_source_edits"] == receipt["child_os_wait_exit"] == 0
                 and receipt["status"] == "SAME_IMAGE_OFFLINE_BASE_REPRODUCED" and absence["absent"] is True
                 and absence["name_exit"] == absence["name_matches"] == absence["owner_exit"] == absence["owner_matches"] == 0,
                 "source #38 lacks closed provider-free TypeError reproduction")
    verdict = artifacts[f"{ASSOCIATION}/public-api-association-verdict-001.json"]
    cues = structural["only_aggregated_failure_cue_counts"]
    _require(original["artifacts"]["request.json"] == EVIDENCE[request_path]
             and original["artifacts"]["structural-evidence.json"] == EVIDENCE[structural_path]
             and structural["official_driver_closed"] is structural["official_score_input_unchanged"] is True
             and structural["mocha_failing_summary_count"] == structural["mocha_passing_summary_count"] == 0
             and structural["official_parser_status_counts_after_diagnostic_stderr"] == {}
             and cues["node_module_load_type_error"] > 0 and cues["mocha_file_loading_stack"] > 0
             and verdict["instance_id"] == INSTANCE and verdict["position"] == POSITION
             and verdict["current_local_T"] == "UNKNOWN" and verdict["named_target_failures_observed"] == 0
             and verdict["public_task_sha256"] == row["public_question_sha256"]
             and verdict["offline_case_controls_sha256"] == EVIDENCE[association_path]
             and verdict["model_calls"] == verdict["downloads"] == verdict["source_edits"] == 0
             and verdict["private_test_paths_names_bodies_or_raw_logs_exported"] is False
             and verdict["cause_bound_to_explicit_public_API"] is verdict["top_worktree_stack_path_is_verified_unchanged_public_source"] is False,
             "source #38 failure is pretest and its association with a public API is unverified")
    return qualified, spec


def verified_record(manifest, manifest_sha, ledger):
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and ledger.parent.name == "vibemembench-online-20261124-001",
             "source #38 hold requires the active Vibe manifest and canonical ledger")
    row = manifest["rows"][POSITION - 1]
    _require(row["position"] == POSITION and row["phase"] == "history_source"
             and row["instance_id"] == INSTANCE and len(row["arms"]) == 1
             and row["arms"][0]["arm_id"] == ARM and row["arms"][0]["condition"] == "ACQUIRE_FRESH_HISTORY"
             and sum(len(old["arms"]) for old in manifest["rows"][:POSITION - 1]) == SLOT_INDEX,
             "source #38 is not at its exact source-only schedule slot #40")
    artifacts = _load_evidence(ledger.parent)
    _verify_frontier(artifacts, ledger)
    qualified, spec = _verify_environment(artifacts, row)
    return {"schema": SCHEMA, "benchmark": "vibemembench", "manifest_sha256": MANIFEST_SHA,
            "position": POSITION, "native_slot": SLOT_INDEX + 1, "arm_id": ARM, "instance_id": INSTANCE,
            "base_commit": row["base_commit"], "image_id": qualified["image_id"],
            "evaluator_spec_sha256": spec["evaluator_spec_sha256"],
            "status": "not_executed_environment_unavailable", "reason": "pretest_overlay_typeerror_stock_target_unverified",
            "provider_calls": 0, "formal_dispatch_authorized": False, "bank_write": False,
            "evidence_sha256": EVIDENCE.copy()}
