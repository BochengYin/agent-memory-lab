"""Exact, separately evidenced non-execution of VibeMemBench source #30."""

from hashlib import sha256
import re

from tools.memory_rule_search.loop import parse_json

from .vibe_source_26_hold import ABSENT, MANIFEST_SHA, RECORD_NAME as PRIOR_RECORD_NAME, SCHEMA, _require


SLOT_INDEX = 29
PRIOR_RECORD_SHA = "c6116fc0ffa32e52cbfc9a148368712780dcc6392964c647c1d7ce000a498239"
RECORD_NAME = "vibe-source-00030-unavailable.json"
INSTANCE = "joelittlejohn__jsonschema2pojo-529"
ARM = f"vibemembench/{INSTANCE}/seed"
COORDINATE = "org.jsonschema2pojo:jsonschema2pojo:pom:0.4.22-SNAPSHOT"
QUALIFICATION = f"preflight/runtime-qualification-008/{INSTANCE}"
ENGINEERING = "preflight/engineering-maven-source529-001"
DERIVED = f"{ENGINEERING}/parent-only-coordinate-diagnostic-001"
STOP_AUDIT = "preflight/campaign-005-stopped-audit-001/closed.json"
SHA256 = re.compile(r"[a-f0-9]{64}\Z")

# Actual terminal, OS wait, and independent observation for campaign-005.
FRONTIER_EVIDENCE = {
    "campaign-005/request.json": "d2074fe55e97390b31505d7c9f8a32ff83c69621b0dd841f7bbd6b8263486e17",
    "campaign-005/closed.json": "69764833faa19c00a2982e5437e9b0764d9b11ee9162d4499aa377a25ee5b4de",
    "campaign-005-os-wait.json": "5e05aa15f5b0a141f77d1c842fda80786302896d254b27a802b72f5d99f2fed4",
    STOP_AUDIT: "053fd450e0300f92dd7d2dc697e412046109c6e949eb55b2857f7f143d402518",
}
ENVIRONMENT_EVIDENCE = {
    f"native-001/{PRIOR_RECORD_NAME}": PRIOR_RECORD_SHA,
    f"{ENGINEERING}/request.json": "6841c7fe7a753f6532464b49856646afd31da053f5b10b99ffeffc9f67b7d744",
    f"{ENGINEERING}/closure.json": "7030fe1a688e8696b392b4543a3c59c751470f3def2b3f31d6f4796c7885fd87",
    f"{QUALIFICATION}/qualification.json": "e264614583334b0a25fffcd21fa0964cef69fbbb46076752d8319df92d78daa7",
    f"{QUALIFICATION}/base/receipt.json": "e02e9fa3ab9fc549c3ab96694b561ad2556624183977276b89c56384d43d7974",
    f"{QUALIFICATION}/reference/receipt.json": "cc5f356bdd152fd5d62f596abe73a630d748afa4d4cc47b4d3c9af88836f481b",
    f"{ENGINEERING}/parent-only-controls-001/closure.json": "48af46155fa0eeb13dfdeea8369c62e03c149713b389f2c23fb73711e1660973",
    f"{DERIVED}/closure.json": "94c193c2a7a3228586b64334fb576ea0020f3b2aa842c2a1eeec1a1b9a24be19",
    f"{DERIVED}/coordinate-comparison-001.json": "e9152453cfdefd1e8500a385ec83202c5939102f3628a772da8a66e446473877",
    f"{DERIVED}/public-snapshot-availability-001.json": "ca788e8e4e6f124fee7eb8bda61878a7a65c955e3d710fb439537865bd7388e5",
}


def _load_evidence(root, pins):
    documents = {}
    for relative, expected in pins.items():
        path = root / relative
        _require(path.resolve() == path and path.is_file() and path.stat().st_size <= 1024 * 1024,
                 "ordinary bounded source #30 evidence required")
        raw = path.read_bytes()
        _require(sha256(raw).hexdigest() == expected, "source #30 evidence commitment differs")
        documents[relative] = parse_json(raw)
    return documents


def _verify_frontier(artifacts, ledger):
    request = artifacts["campaign-005/request.json"]
    terminal = artifacts["campaign-005/closed.json"]
    wait = artifacts["campaign-005-os-wait.json"]
    stop = artifacts[STOP_AUDIT]
    _require(stop["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and stop["campaign_terminal_metadata"] == terminal and stop["controller_os_wait"] == wait
             and stop["controller_pid_absent"] is True and stop["independent_docker_query"] == ABSENT
             and stop["frontier_authorization_exists"] is stop["frontier_native_request_exists"]
             is stop["credit_stop_receipt_exists"] is False
             and request["schema"] == terminal["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == terminal["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == terminal["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == str(ledger) and request["planned_arms"] == 2627
             and request["previously_closed_arms"] == terminal["prev_closed_arms"] == 25
             and request["previously_accounted_schedule_arms"] == terminal["prev_accounted_schedule_arms"] == 26
             and terminal["instance_id"] == INSTANCE and terminal["position"] == SLOT_INDEX + 1
             and terminal["closed_arms"] == 28 and terminal["accounted_schedule_arms"] == 29
             and terminal["pending_arm"] is None and terminal["phase"] == "environment"
             and terminal["status"] == "execution_fault" and wait["pid"] == request["pid"]
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["closed_sha256"] == FRONTIER_EVIDENCE["campaign-005/closed.json"]
             and wait["request_sha256"] == FRONTIER_EVIDENCE["campaign-005/request.json"],
             "source #30 lacks the real stopped pre-dispatch and exact absence audit")


def _verify_environment(artifacts, row):
    request = artifacts[f"{ENGINEERING}/request.json"]
    stock = artifacts[f"{ENGINEERING}/closure.json"]
    checked = artifacts[f"{QUALIFICATION}/qualification.json"]
    spec = checked["binding"]
    _require(request["instance_id"] == stock["instance_id"] == checked["instance_id"] == INSTANCE
             and request["position"] == stock["position"] == SLOT_INDEX + 1
             and request["arm_manifest_sha256"] == MANIFEST_SHA and request["binding"] == spec
             and request["public_prompt_sha256"] == row["public_question_sha256"]
             and request["provider_calls_allowed"] == stock["provider_calls"] == 0
             and request["evaluator_network"] == "none" and request["image_changed"] is False
             and request["public_dependency_cache_staged"] is False
             and stock["status"] == "STOCK_QUALIFICATION_STOPPED" and stock["child_os_wait_exit"] == 1
             and stock["all_three_owned_resources_absent"] is True
             and stock["qualification_sha256"] == ENVIRONMENT_EVIDENCE[f"{QUALIFICATION}/qualification.json"]
             and checked["verified"] is checked["provider_called"] is False and checked["owned_absence"] == ABSENT
             and spec["base_commit"] == row["base_commit"] and spec["repository"] == row["repository"]
             and checked["base_target"] is checked["reference_target"] is None,
             "source #30 lacks independently closed stock qualification for its exact environment")
    for mode in ("base", "reference"):
        relative = f"{QUALIFICATION}/{mode}/receipt.json"
        control = artifacts[relative]
        _require(checked[f"{mode}_sha256"] == stock["controls"][mode]["receipt_sha256"] == ENVIRONMENT_EVIDENCE[relative]
                 and control["mode"] == mode and control["instance_id"] == INSTANCE
                 and control["base_commit"] == row["base_commit"] and control["platform_image"] == spec["platform_image"]
                 and control["local_platform_config_id"] == checked["image_id"]
                 and control["official_command_sha256"] == spec["command_sha256"]
                 and control["owned_absence_verified"] is True and control["provider_called"] is False
                 and control["test_execution_witness"] is True and control["test_exit_code"] == 1
                 and control["target"] is control["regression"] is None,
                 "source #30 stock controls differ from the unscored qualification")
    first_path = f"{ENGINEERING}/parent-only-controls-001/closure.json"
    derived_path = f"{DERIVED}/closure.json"
    first, derived = (artifacts[path] for path in (first_path, derived_path))
    for receipt in (first, derived):
        _require(receipt["instance_id"] == INSTANCE and receipt["position"] == SLOT_INDEX + 1
                 and receipt["model_calls"] == receipt["new_downloads"] == receipt["live_source_edits"] == 0
                 and receipt["formal_dispatch_authorized"] is False and receipt["child_os_wait_exit"] == 0
                 and receipt["status"] == "DERIVED_OFFLINE_CONTROLS_CLOSED" and receipt["both_registered_resources_absent"] is True
                 and receipt["original_stock_closure_sha256"] == ENVIRONMENT_EVIDENCE[f"{ENGINEERING}/closure.json"],
                 "source #30 lacks its provider-free offline diagnosis")
    comparison_path = f"{DERIVED}/coordinate-comparison-001.json"
    comparison = artifacts[comparison_path]
    snapshot = artifacts[f"{DERIVED}/public-snapshot-availability-001.json"]
    _require(derived["prior_derived_closure_sha256"] == ENVIRONMENT_EVIDENCE[first_path]
             and comparison["closed_control_sha256"] == ENVIRONMENT_EVIDENCE[derived_path]
             and comparison["model_calls"] == snapshot["model_calls"] == snapshot["artifact_or_source_downloads"] == 0
             and comparison["formal_target_score_observed"] is False and comparison["regression_has_declared_tests"] is False
             and comparison["baseline"]["missing_project_parent"] == snapshot["coordinate"] == COORDINATE
             and comparison["baseline"]["exact_snapshot_bytes_verified"] is False
             and snapshot["sampled_endpoints_only"] is True and snapshot["snapshot_pom_timestamped_version_observed"] is False
             and snapshot["historical_snapshot_bytes_independently_pinned"] is False
             and snapshot["previous_diagnostic_sha256"] == ENVIRONMENT_EVIDENCE[comparison_path],
             "source #30 lacks the exact unpinned immutable snapshot diagnosis")
    return checked, spec


def verified_record(manifest, manifest_sha, ledger):
    """Reproduce the sole permitted source #30 non-execution after real stop evidence."""
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and ledger.parent.name == "vibemembench-online-20261124-001",
             "source #30 hold requires the active Vibe manifest and canonical ledger")
    row = manifest["rows"][SLOT_INDEX]
    _require(row["position"] == SLOT_INDEX + 1 and row["phase"] == "history_source"
             and row["instance_id"] == INSTANCE and len(row["arms"]) == 1
             and row["arms"][0]["arm_id"] == ARM and row["arms"][0]["condition"] == "ACQUIRE_FRESH_HISTORY"
             and sum(len(old["arms"]) for old in manifest["rows"][:SLOT_INDEX]) == SLOT_INDEX,
             "source #30 is not at its exact source-only schedule slot")
    _require(all(type(expected) is str and SHA256.fullmatch(expected) for expected in FRONTIER_EVIDENCE.values()),
             "source #30 actual campaign-005 stop, OS wait, and independent closure pins are still required")
    pins = {**ENVIRONMENT_EVIDENCE, **FRONTIER_EVIDENCE}
    artifacts = _load_evidence(ledger.parent, pins)
    _verify_frontier(artifacts, ledger)
    checked, spec = _verify_environment(artifacts, row)
    return {"schema": SCHEMA, "benchmark": "vibemembench", "manifest_sha256": MANIFEST_SHA,
            "position": SLOT_INDEX + 1, "arm_id": ARM, "instance_id": INSTANCE, "base_commit": row["base_commit"],
            "image_id": checked["image_id"], "evaluator_spec_sha256": spec["evaluator_spec_sha256"],
            "status": "not_executed_environment_unavailable", "reason": "exact_offline_snapshot_parent_not_pinned",
            "provider_calls": 0, "formal_dispatch_authorized": False, "bank_write": False,
            "evidence_sha256": pins}
