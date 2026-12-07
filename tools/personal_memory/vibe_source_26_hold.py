"""One provider-free disposition for VibeMemBench's unavailable source #26."""

from hashlib import sha256
from pathlib import Path

from tools.memory_rule_search.loop import parse_json


SCHEMA = "personal-memory/vibe-source-environment-hold/v1"
MANIFEST_SHA = "1e79b1fe4439708755fd2c23948cb4fb064d764e8903ecd61eec8adaa7752a63"
SLOT_INDEX = 25
RECORD_NAME = "vibe-source-00026-unavailable.json"
INSTANCE = "joelittlejohn__jsonschema2pojo-501"
ARM = f"vibemembench/{INSTANCE}/seed"
QUALIFICATION = f"preflight/runtime-qualification-007/{INSTANCE}"
ENGINEERING = "preflight/engineering-maven-source501-001"
STOP_AUDIT = "preflight/campaign-004-stopped-audit-001/closed.json"
EVIDENCE = {
    STOP_AUDIT: "077ed24eb19448f0313d1172012626e7c9069d7a57f1571244dd277227c559ac",
    f"{ENGINEERING}/parent-stage-comparison-001.json": "32cfaf69ded12a0e7f3f60ed37f351c51f5ab5cba53b3f36feb14fb2374f7541",
    f"{ENGINEERING}/official-recipe-audit-001.json": "2f15fc33f39d7c6f24910840a14c7239548429398652c30159101a7d3e1d84fb",
    f"{QUALIFICATION}/qualification.json": "ff43eadc60a0db1833d663ce6473e7d147f0d71a753befbfd38020ffdfa386c6",
    f"{QUALIFICATION}/base/receipt.json": "76b3bdb2ae1edc2b07e241ff3342b2aef4017bae79c32333bea849016dde5b26",
    f"{QUALIFICATION}/reference/receipt.json": "0b30e4a69550e85f3ce40b1d5efc1fed0667d67aecb82f2d4da08d7281c9171a",
    "campaign-004/request.json": "ba991aa5a6bcbbc202ad7287a6e0cf5c9183c23c3f830df7a73b4a98ac25d005",
    "campaign-004/closed.json": "4db3a86be006793d5bf71b2686898ebb2f9e615619712641c73aa93b1cc69aba",
    "campaign-004-os-wait.json": "9b9a300e2fb6292be23094e972b4ef8388bb8d8bd89d7dece416337033e9c280",
}
ABSENT = {"exit_code": 0, "present_names": [], "status": "absent"}


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _evidence(root, relative):
    path = root / relative
    _require(path.resolve() == path and path.is_file() and path.stat().st_size <= 1024 * 1024,
             "ordinary bounded source #26 evidence required")
    raw = path.read_bytes()
    _require(sha256(raw).hexdigest() == EVIDENCE[relative], "source #26 evidence commitment differs")
    return parse_json(raw)


def verified_record(manifest, manifest_sha, ledger):
    """Reproduce the sole permitted non-execution record from old, pinned metadata."""
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and Path(ledger).name == "native-001"
             and ledger.parent.name == "vibemembench-online-20261124-001",
             "source #26 hold requires the active Vibe manifest and canonical ledger")
    row = manifest["rows"][SLOT_INDEX]
    _require(row["position"] == SLOT_INDEX + 1 and row["phase"] == "history_source"
             and row["instance_id"] == INSTANCE and len(row["arms"]) == 1
             and row["arms"][0]["arm_id"] == ARM and row["arms"][0]["condition"] == "ACQUIRE_FRESH_HISTORY"
             and sum(len(old["arms"]) for old in manifest["rows"][:SLOT_INDEX]) == SLOT_INDEX,
             "source #26 is not at its exact source-only schedule slot")
    root = ledger.parent
    artifacts = {relative: _evidence(root, relative) for relative in EVIDENCE}
    stop = artifacts[STOP_AUDIT]
    closed, request, waited = (artifacts[path] for path in (
        "campaign-004/closed.json", "campaign-004/request.json", "campaign-004-os-wait.json"))
    _require(stop["campaign_terminal_metadata"] == closed and stop["controller_os_wait"] == waited
             and stop["controller_pid_absent"] is True and stop["independent_docker_query"] == ABSENT
             and stop["frontier_authorization_exists"] is stop["frontier_native_request_exists"]
             is stop["credit_stop_receipt_exists"] is False
             and closed["manifest_sha256"] == request["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == str(ledger) and closed["instance_id"] == INSTANCE
             and closed["position"] == SLOT_INDEX + 1 and closed["closed_arms"] == SLOT_INDEX
             and closed["pending_arm"] is None and closed["phase"] == "environment"
             and closed["status"] == "execution_fault" and waited["pid"] == request["pid"]
             and waited["request_pid_matches_waited_child"] is True and waited["observed_wait_returncode"] == 1
             and waited["closed_sha256"] == EVIDENCE["campaign-004/closed.json"]
             and waited["request_sha256"] == EVIDENCE["campaign-004/request.json"],
             "source #26 lacks the stopped pre-dispatch and exact absence audit")
    checked = artifacts[f"{QUALIFICATION}/qualification.json"]
    spec = checked["binding"]
    _require(checked["instance_id"] == INSTANCE and spec["base_commit"] == row["base_commit"]
             and checked["verified"] is checked["provider_called"] is False and checked["owned_absence"] == ABSENT
             and checked["base_target"] is checked["reference_target"] is None,
             "source #26 did not demonstrate failed provider-free qualification")
    for mode in ("base", "reference"):
        relative = f"{QUALIFICATION}/{mode}/receipt.json"
        control = artifacts[relative]
        _require(checked[f"{mode}_sha256"] == EVIDENCE[relative] and control["mode"] == mode
                 and control["instance_id"] == INSTANCE and control["base_commit"] == row["base_commit"]
                 and control["platform_image"] == spec["platform_image"]
                 and control["local_platform_config_id"] == checked["image_id"]
                 and control["official_command_sha256"] == spec["command_sha256"]
                 and control["owned_absence_verified"] is True and control["provider_called"] is False
                 and control["test_execution_witness"] is True and control["test_exit_code"] == 1
                 and control["target"] is control["regression"] is None,
                 "source #26 offline control receipt differs from the unscored qualification")
    comparison_path = f"{ENGINEERING}/parent-stage-comparison-001.json"
    comparison = artifacts[comparison_path]
    recipe = artifacts[f"{ENGINEERING}/official-recipe-audit-001.json"]
    _require(comparison["status"] == "FORMAL_T_UNKNOWN_BLOCKED_BEFORE_TEST" and comparison["model_calls"] == 0
             and comparison["formal_target_test_executed"] is comparison["R_defined"] is False
             and comparison["exact_build_with_parent"] == "project_model_failed_dependency_version_missing_before_reactor"
             and comparison["images_or_container_network_changed"] is comparison["live_evaluator_source_changed"]
             is comparison["official_command_changed"] is False
             and recipe["status"] == "OFFICIAL_VERSION_PROVISION_NOT_OBSERVED"
             and recipe["source_row"]["instance_id"] == INSTANCE
             and recipe["source_row"]["base_commit"] == row["base_commit"]
             and recipe["structured_prior_offline_control_sha256"] == EVIDENCE[comparison_path],
             "source #26 lacks the exact provider-free Maven and official recipe diagnosis")
    return {"schema": SCHEMA, "benchmark": "vibemembench", "manifest_sha256": MANIFEST_SHA,
            "position": SLOT_INDEX + 1, "arm_id": ARM, "instance_id": INSTANCE, "base_commit": row["base_commit"],
            "image_id": checked["image_id"], "evaluator_spec_sha256": spec["evaluator_spec_sha256"],
            "status": "not_executed_environment_unavailable", "reason": "offline_evaluator_dependency_version_unavailable",
            "provider_calls": 0, "formal_dispatch_authorized": False, "bank_write": False,
            "evidence_sha256": EVIDENCE.copy()}
