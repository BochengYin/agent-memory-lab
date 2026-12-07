"""Exact non-execution witness for VibeMemBench source row #51, native slot #53."""

from hashlib import sha256

from tools.memory_rule_search.loop import parse_json

from .vibe_source_26_hold import ABSENT, MANIFEST_SHA, SCHEMA, _require


POSITION = 51
SLOT_INDEX = 52
RECORD_NAME = "vibe-source-00051-unavailable.json"
INSTANCE = "allegro__marathon-consul-120"
ARM = f"vibemembench/{INSTANCE}/seed"
QUALIFICATION = f"preflight/runtime-qualification-012/{INSTANCE}"
PROBE = "preflight/engineering-go-source120-001"
CAMPAIGN_REQUEST = "campaign-009/request.json"
CAMPAIGN_TERMINAL = "campaign-009/closed.json"
CAMPAIGN_WAIT = "campaign-009-os-wait.json"
STOP_AUDIT = "preflight/campaign-009-stopped-audit-001/closed.json"
EVIDENCE = {
    "native-001/vibe-source-00026-unavailable.json": "c6116fc0ffa32e52cbfc9a148368712780dcc6392964c647c1d7ce000a498239",
    "native-001/vibe-source-00030-unavailable.json": "f1f93e9524e6210284ffaabdf739016eab3f1bf118f52d86391fbcde354e2378",
    "native-001/vibe-source-00038-unavailable.json": "4850342c3d1c34f89e9d89f362a26f50c303ce4c00db418b5dac91b6fd1d988d",
    "native-001/vibe-source-00044-unavailable.json": "a7d9803d18d12c38fd25491087072fff9fec9c4d3b70dd5a6a03f321db17790a",
    CAMPAIGN_REQUEST: "e772805dd4d1b34d4248fda147d4be87c90aac25c96914358c966ca2509c23c0",
    CAMPAIGN_TERMINAL: "68775ce80c988d3514b9d4a901d9433f1e154c7b1cba74799b5f820a292c1910",
    CAMPAIGN_WAIT: "ade791ed31e2286d0a0a3b1b7e2be43a6e49879b40e4a056c81d25c6338fc0be",
    STOP_AUDIT: "d28c4ef428c2b4c3d2e3fc5252a4128ae2c3713067a40448524c0c6cd801ce6a",
    f"{QUALIFICATION}/qualification.json": "50c5dda45c89928f85ff348b59ccfd98ed98915076bb13f4a69e8b9834825556",
    f"{QUALIFICATION}/base/receipt.json": "5f88acf334e93e2ba6ec3bc2002b78f29dc58439cfb0bf3810fc9fa5620c6930",
    f"{QUALIFICATION}/reference/receipt.json": "fe78ba168a1929a6ffb6eae981ab6b2d16f9f6bb20277be4764d44f96b927f9d",
    f"{PROBE}/request.json": "3ef0772392e04edd2c5f630720ab86bf3ba2d40035d470728888eec67200b359",
    f"{PROBE}/closure.json": "2e0ef2c61f6f7b67e531601afd35bd5421c3e98eb30a238caa23ac0eb61238b0",
    f"{PROBE}/availability-verdict-001.json": "f35f5e535ea23f04b5a5a2ad610bc3064275121025f8024c3196cc7a6f69a050",
    f"{PROBE}/base/receipt.json": "411567a482dec3f3069f9acd1668bfb1ef5a9850eead492dbbab08abfa696080",
    f"{PROBE}/reference/receipt.json": "fa5cc463662069a2f33f7fb5cde14b3d3d43e8f7b87fc99c2eec15ee243cf0f8",
}


def _load(root):
    documents = {}
    for relative, expected in EVIDENCE.items():
        path = root / relative
        _require(path.resolve() == path and path.is_file() and path.stat().st_size <= 1024 * 1024,
                 "ordinary bounded source #51 evidence required")
        raw = path.read_bytes()
        _require(sha256(raw).hexdigest() == expected, "source #51 evidence commitment differs")
        documents[relative] = parse_json(raw)
    return documents


def _verify_frontier(data, ledger):
    request, closed, wait, stop = (data[path] for path in (CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT, STOP_AUDIT))
    _require(stop["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and stop["campaign_terminal_metadata"] == closed and stop["controller_os_wait"] == wait
             and stop["controller_pid_absent"] is True and stop["independent_docker_query"] == ABSENT
             and len(set(stop["docker_exact_names"])) == len(stop["docker_exact_names"]) == 33
             and stop["frontier_authorization_exists"] is stop["frontier_native_request_exists"]
             is stop["credit_stop_receipt_exists"] is False
             and request["schema"] == closed["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == closed["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == closed["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == str(ledger) and request["planned_arms"] == 2627
             and request["previously_closed_arms"] == closed["prev_closed_arms"] == 42
             and request["previously_accounted_schedule_arms"] == closed["prev_accounted_schedule_arms"] == 46
             and closed["instance_id"] == INSTANCE and closed["position"] == POSITION
             and closed["closed_arms"] == 48 and closed["accounted_schedule_arms"] == SLOT_INDEX
             and closed["pending_arm"] is None and closed["phase"] == "environment"
             and closed["status"] == "execution_fault" and wait["pid"] == request["pid"]
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["closed_sha256"] == EVIDENCE[CAMPAIGN_TERMINAL]
             and wait["request_sha256"] == EVIDENCE[CAMPAIGN_REQUEST],
             "source #51 lacks the real stopped pre-dispatch and exact absence audit")


def _verify_environment(data, row):
    qual_path = f"{QUALIFICATION}/qualification.json"
    request_path, closure_path, verdict_path = (f"{PROBE}/{name}" for name in (
        "request.json", "closure.json", "availability-verdict-001.json"))
    qual, request, closure, verdict = (data[path] for path in (qual_path, request_path, closure_path, verdict_path))
    spec = qual["binding"]
    _require(qual["instance_id"] == request["instance_id"] == closure["instance_id"] == verdict["instance_id"] == INSTANCE
             and request["position"] == closure["position"] == verdict["position"] == POSITION
             and spec["base_commit"] == verdict["public_base_commit"] == row["base_commit"] and spec["repository"] == row["repository"]
             and spec == request["evaluator_binding"] and request["stock_receipt_sha256"] == EVIDENCE[qual_path]
             and qual["verified"] is qual["provider_called"] is False and qual["owned_absence"] == ABSENT
             and qual["base_target"] is None and qual["reference_target"] is True
             and qual["baseline_regression"] is qual["reference_regression"] is True,
             "source #51 lacks the exact unknown baseline and passing named stock reference qualification")
    stock = verdict["all_closed_controls"]
    for group, directory in (("original", QUALIFICATION), ("same_image_diagnostic", PROBE)):
        for mode, target, exit_code in (("base", None, 2), ("reference", True, 1)):
            path = f"{directory}/{mode}/receipt.json"
            control, summarized = data[path], stock[group][mode]
            target_counts, regressions = control["target_counts"], control["regression_counts"]
            drift = group == "same_image_diagnostic" and mode == "reference"
            _require(summarized["sha256"] == EVIDENCE[path]
                     and all(summarized[key] == control[key] for key in (
                         "test_exit_code", "target_counts", "regression_counts", "test_execution_witness", "official_passed_match"))
                     and control["mode"] == mode and control["instance_id"] == INSTANCE
                     and control["base_commit"] == row["base_commit"] and control["platform_image"] == spec["platform_image"]
                     and control["local_platform_config_id"] == qual["image_id"]
                     and control["official_command_sha256"] == spec["command_sha256"] and control["official_parser"] == spec["parser"]
                     and control["owned_absence_verified"] is True and control["provider_called"] is False
                     and control["test_execution_witness"] is True and control["test_exit_code"] == exit_code
                     and control["target"] is target and control["regression"] is (not drift)
                     and control["official_passed_match"] is False and target_counts["expected"] == 18 and target_counts["failed"] == 0
                     and target_counts["passed"] == (18 if target else 0) and target_counts["unknown"] == (0 if target else 18)
                     and regressions["expected"] == 156 and regressions["unknown"] == 0
                     and (regressions["passed"], regressions["failed"]) == ((155, 1) if drift else (156, 0)),
                     "source #51 stock or independent diagnostic named outcomes differ")
            if group == "original":
                _require(request["stock_controls_sha256"][mode] == qual[f"{mode}_sha256"] == EVIDENCE[path],
                         "source #51 diagnostic does not bind the stock controls")
            else:
                absence = closure["independent_owned_absence"][mode]
                _require(closure["artifacts"][f"{mode}/receipt.json"] == EVIDENCE[path] and absence["absent"] is True
                         and absence["name_exit"] == absence["name_matches"] == absence["owner_exit"] == absence["owner_matches"] == 0,
                         "source #51 independent diagnostic resource closure differs")
    build, drift = verdict["base_build_stage"], verdict["reference_drift"]
    _require(request["score_mutation"] is False and request["provider_calls"] == request["downloads"] == 0
             and closure["provider_calls"] == closure["downloads"] == closure["shared_source_edits"] == 0
             and closure["child_os_wait_exit"] == drift["diagnostic_assertion_exit_due_to_R_difference"] == 1
             and closure["status"] == "DIAGNOSTIC_INCOMPLETE" and closure["artifacts"]["request.json"] == EVIDENCE[request_path]
             and verdict["status"] == "FIXTURE_UNAVAILABLE_BASE_TARGETS_NOT_EXECUTED_AND_REFERENCE_REGRESSION_UNSTABLE"
             and verdict["applies_to_this_exact_case_only"] is True and verdict["go_test_id_or_hidden_payload_exported"] is False
             and verdict["diagnostic_closure_sha256"] == EVIDENCE[closure_path]
             and verdict["model_calls"] == verdict["new_downloads"] == verdict["shared_source_edits"] == 0
             and build["compile_or_build_failure_markers"] > 0 and build["expected_T_start_markers"] == 0
             and build["exact_task_causal_link_verified"] is build["authoritatively_justified_command_or_parser_change"] is False
             and build["compiler_diagnostics"]["matches_bound_to_exact_public_type"] == {}
             and drift["named_T_pass_both"] == 18 and drift["actual_command_exit_both"] == 1
             and (drift["prior_named_R_pass"], drift["diagnostic_named_R_pass"], drift["diagnostic_named_R_fail"]) == (156, 155, 1),
             "source #51 diagnostic does not justify baseline reclassification or remove reference R drift")
    return qual, spec


def verified_record(manifest, manifest_sha, ledger):
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and ledger.parent.name == "vibemembench-online-20261124-001",
             "source #51 hold requires the active Vibe manifest and canonical ledger")
    row = manifest["rows"][POSITION - 1]
    _require(row["position"] == POSITION and row["phase"] == "history_source"
             and row["instance_id"] == INSTANCE and len(row["arms"]) == 1
             and row["arms"][0]["arm_id"] == ARM and row["arms"][0]["condition"] == "ACQUIRE_FRESH_HISTORY"
             and sum(len(old["arms"]) for old in manifest["rows"][:POSITION - 1]) == SLOT_INDEX,
             "source #51 is not at its exact source-only schedule slot #53")
    data = _load(ledger.parent)
    _verify_frontier(data, ledger)
    qual, spec = _verify_environment(data, row)
    return {"schema": SCHEMA, "benchmark": "vibemembench", "manifest_sha256": MANIFEST_SHA,
            "position": POSITION, "native_slot": SLOT_INDEX + 1, "arm_id": ARM, "instance_id": INSTANCE,
            "base_commit": row["base_commit"], "image_id": qual["image_id"], "evaluator_spec_sha256": spec["evaluator_spec_sha256"],
            "status": "not_executed_environment_unavailable", "reason": "go_build_named_target_unknown_and_reference_regression_drift",
            "provider_calls": 0, "formal_dispatch_authorized": False, "bank_write": False,
            "evidence_sha256": EVIDENCE.copy()}
