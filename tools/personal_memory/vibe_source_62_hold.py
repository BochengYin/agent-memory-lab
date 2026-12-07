"""Exact non-execution witness for VibeMemBench source row #62, native slot #65."""

from hashlib import sha256

from tools.memory_rule_search.loop import parse_json

from .vibe_source_26_hold import ABSENT, MANIFEST_SHA, SCHEMA, _require


POSITION = 62
SLOT_INDEX = 64
RECORD_NAME = "vibe-source-00062-unavailable.json"
INSTANCE = "allegro__marathon-consul-147"
ARM = f"vibemembench/{INSTANCE}/seed"
QUALIFICATION = f"preflight/runtime-qualification-014/{INSTANCE}"
PROBE = "preflight/engineering-go-source147-001"
ALTERNATE = "preflight/engineering-go-source147-002"
CAMPAIGN_REQUEST = "campaign-011/request.json"
CAMPAIGN_TERMINAL = "campaign-011/closed.json"
CAMPAIGN_WAIT = "campaign-011-os-wait.json"
STOP_AUDIT = "preflight/campaign-011-stopped-audit-001/closed.json"
EVIDENCE = {
    "native-001/vibe-source-00026-unavailable.json": "c6116fc0ffa32e52cbfc9a148368712780dcc6392964c647c1d7ce000a498239",
    "native-001/vibe-source-00030-unavailable.json": "f1f93e9524e6210284ffaabdf739016eab3f1bf118f52d86391fbcde354e2378",
    "native-001/vibe-source-00038-unavailable.json": "4850342c3d1c34f89e9d89f362a26f50c303ce4c00db418b5dac91b6fd1d988d",
    "native-001/vibe-source-00044-unavailable.json": "a7d9803d18d12c38fd25491087072fff9fec9c4d3b70dd5a6a03f321db17790a",
    "native-001/vibe-source-00051-unavailable.json": "e811bb1f8bff010508e933325489a06f40295da87b06c2a3a53fd60f026a3ed3",
    CAMPAIGN_REQUEST: "3f0513c631c8f94bb81ad3738d02779396ee3da8ee54b00dbf57f7c6d09e0a61",
    CAMPAIGN_TERMINAL: "f40f167f5277686deec36f3d731119da0c681cb2313f0c559476283bd92773a2",
    CAMPAIGN_WAIT: "80e343dc06f2d21747973e8576361d8eed856892eb9ef36389fac5553dbda641",
    STOP_AUDIT: "f8d47278fb93aaf4534aa0fdfa2ec3b7936f7f61b4b04d8439dec2810fb83196",
    f"{QUALIFICATION}/qualification.json": "83a34fb14ae42edafa77ffe95ae49fbdcbc45ef9a900149bb0afa2659181df29",
    f"{QUALIFICATION}/base/receipt.json": "255cd523553da389c3dd9be4b94143f2d3d76d27bda862fc3d7c72fd4536d1dc",
    f"{QUALIFICATION}/reference/receipt.json": "758f2c768c794d6d4bb48e50bbdc92bb8f29f4894d69b9bb67c5034a626df5a1",
    f"{PROBE}/request.json": "99d0882c1a0e233041098bb453b9bc08ab06de03ada6440076dd3705818d2c62",
    f"{PROBE}/closure.json": "52a0ed2077a72e5f7e78009334209d13979838170177786b1edb9ea7c41b334a",
    f"{PROBE}/runtime-diagnosis.json": "68a9849cd7cddfe2ceaf39bc69ba73dacbea26614b7d02567579bf34f3c30452",
    f"{PROBE}/base/receipt.json": "ad0ec9e80efc3479b7ae32985765015d004c11c95b9e09172e1bbbe9983a72e5",
    f"{PROBE}/reference/receipt.json": "ef7ed71082b1574cd2be09e134ca5a3004b7ee349d6f4138e0951dcb2b550b8f",
    f"{ALTERNATE}/request.json": "f0f906767e4e7696d287e8e7cf5bdbfa7d26958d0f51620125e26720b99b164f",
    f"{ALTERNATE}/closure.json": "722a948e8e961a0950fc2c2c9dbd3b73752f43b095d1f8f308046854bc046771",
    f"{ALTERNATE}/diagnostic.json": "62d74a6e3da15a60234f39dcb8e640da3f58f57e5cd5d72732e57b4956594c6c",
    f"{ALTERNATE}/no-public-link-verdict.json": "283c207b2fe5378f71a78b277c338b1b4679ebdfa9ac780cc374478c284704c2",
    f"{ALTERNATE}/container-request.json": "535d2c1deade528bf4d8d287e79669ef9b5c1ed15f6f3fc53ba1a2984e23afc8",
    f"{ALTERNATE}/container-cleanup.json": "e5a89ab3edfaaad5ec1439fb51239c17af78483b022a13954399bde214d59a69",
}


def _read(root, relative, expected):
    path = root / relative
    _require(path.is_relative_to(root) and ".." not in path.parts and path.resolve() == path
             and path.is_file() and path.stat().st_size <= 1024 * 1024, "ordinary bounded source #62 evidence required")
    raw = path.read_bytes()
    _require(sha256(raw).hexdigest() == expected, "source #62 evidence commitment differs")
    return parse_json(raw)


def _load(root):
    return {relative: _read(root, relative, expected) for relative, expected in EVIDENCE.items()}


def _verify_alternate(data, qual, spec):
    request, closure, diagnostic, verdict, resource, cleanup = (data[f"{ALTERNATE}/{name}.json"] for name in (
        "request", "closure", "diagnostic", "no-public-link-verdict", "container-request", "container-cleanup"))
    original = EVIDENCE[f"{PROBE}/runtime-diagnosis.json"]
    absence = closure["independent_owned_absence"]
    _require(request["instance_id"] == closure["instance_id"] == verdict["instance_id"] == resource["instance_id"] == INSTANCE
             and request["position"] == closure["position"] == verdict["position"] == POSITION
             and request["prior_diagnosis_sha256"] == closure["prior_diagnosis_sha256"] == original
             and request["qualification_sha256"] == EVIDENCE[f"{QUALIFICATION}/qualification.json"]
             and request["same_production_base_commit"] == resource["base_commit"] == spec["base_commit"]
             and request["same_image_id"] == verdict["qualified_image_id_used"] == qual["image_id"]
             and resource["platform_image"] == spec["platform_image"] and request["same_test_patch_sha256"] == spec["test_patch_sha256"]
             and request["official_command_sha256"] == verdict["official_command_sha256"] == spec["command_sha256"]
             and request["network"] == resource["network"] == "none" and request["formal_score_produced"] is False
             and closure["schema"] == "vibe-exact-go-compiler-transport-diagnostic/v1" and closure["status"] == "CLOSED"
             and closure["child_os_wait_exit"] == closure["formal_scores_produced"] == closure["downloads"] == closure["shared_source_edits"] == 0
             and request["provider_calls"] == closure["provider_calls"] == diagnostic["provider_calls"] == verdict["provider_calls"] == 0
             and all(closure["artifacts"][name] == EVIDENCE[f"{ALTERNATE}/{name}"] for name in (
                 "request.json", "diagnostic.json", "container-request.json", "container-cleanup.json"))
             and absence["absent"] is cleanup["absent"] is True and resource["name"] == cleanup["name"]
             and absence["name_filter"] == f"^/{resource['name']}$"
             and absence["name_request_sha256"] == EVIDENCE[f"{ALTERNATE}/container-request.json"]
             and absence["name_exit"] == absence["name_matches"] == absence["owner_exit"] == absence["owner_matches"] == cleanup["remove_exit"] == 0,
             "source #62 alternate diagnostic lacks exact binding, OS wait, or independent resource closure")
    links = {"go_transport_closure": f"{ALTERNATE}/closure.json", "go_transport_diagnostic": f"{ALTERNATE}/diagnostic.json",
             "go_transport_request": f"{ALTERNATE}/request.json", "orig_diagnosis": f"{PROBE}/runtime-diagnosis.json",
             "orig_diagnostic_closure": f"{PROBE}/closure.json"}
    _require(all(verdict["evidence"][key] == {"path": path, "sha256": EVIDENCE[path]} for key, path in links.items())
             and verdict["schema"] == "vibe-exact-go-compiler-transport-disposition/v1"
             and verdict["status"] == "NO_PUBLIC_CAUSAL_LINK_STOCK_TARGET_REMAINS_UNQUALIFIED"
             and verdict["baseline_formal_T"] == "UNKNOWN"
             and verdict["baseline_formal_R"] == verdict["reference_formal_T"] == verdict["reference_formal_R"] == "PASS"
             and verdict["compiler_or_decoder_diagnostic_at_public_field_location_count"] == verdict["typed_stderr_compiler_diagnostic_count"] == 0
             and verdict["independent_exact_owned_absence"] is verdict["exact_byte_reproduction_of_prior_baseline_stderr"]
             is verdict["independent_diagnostic_stderr_capture_positive_control"] is True
             and verdict["formal_scores_produced"] == verdict["source_changes"] == 0
             and verdict["connectivity_text_attributed_as_cause"] is verdict["raw_test_or_diagnostic_text_retained"] is False
             and diagnostic["driver_complete"] is diagnostic["stderr_positive_control_passed"]
             is diagnostic["same_baseline_package_build_failure_count_reproduced"] is True
             and diagnostic["go_exit_code"] == verdict["baseline_go_exit"] == 1
             and diagnostic["stdout"]["type_counts"]["build_summary_build_failed"] == verdict["baseline_go_build_failed_summary_count"] == 5
             and diagnostic["stderr"]["bytes"] == verdict["stderr_output_bytes"] == 96
             and all(diagnostic[stream]["exact_allowlisted_public_field_line_diagnostic_counts"] == {} for stream in ("stdout", "stderr"))
             and diagnostic["stderr"]["type_counts"] == {}
             and diagnostic["formal_score_produced"] is diagnostic["production_score_changed"]
             is diagnostic["sensitive_stdout_stderr_or_raw_test_names_persisted"] is False,
             "source #62 alternate diagnostic supplies no confirmed public link or basis for a formal score change")


def _verify_frontier(data, ledger):
    request, closed, wait, stop = (data[path] for path in (CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT, STOP_AUDIT))
    _require(stop["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and stop["campaign_terminal_metadata"] == closed and stop["controller_os_wait"] == wait
             and stop["controller_pid_absent"] is True and stop["independent_docker_query"] == ABSENT
             and len(set(stop["docker_exact_names"])) == len(stop["docker_exact_names"]) == 13
             and stop["frontier_authorization_exists"] is stop["frontier_native_request_exists"]
             is stop["credit_stop_receipt_exists"] is False
             and request["schema"] == closed["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == closed["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == closed["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == str(ledger) and request["planned_arms"] == 2627
             and request["previously_closed_arms"] == closed["prev_closed_arms"] == 57
             and request["previously_accounted_schedule_arms"] == closed["prev_accounted_schedule_arms"] == 62
             and closed["instance_id"] == INSTANCE and closed["position"] == POSITION
             and closed["closed_arms"] == 59 and closed["accounted_schedule_arms"] == SLOT_INDEX
             and closed["pending_arm"] is None and closed["phase"] == "environment"
             and closed["status"] == "execution_fault" and wait["pid"] == request["pid"]
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["closed_sha256"] == EVIDENCE[CAMPAIGN_TERMINAL]
             and wait["request_sha256"] == EVIDENCE[CAMPAIGN_REQUEST],
             "source #62 lacks the real stopped pre-dispatch and exact absence audit")


def _verify_environment(data, row):
    qual_path = f"{QUALIFICATION}/qualification.json"
    request_path, closure_path, verdict_path = (f"{PROBE}/{name}" for name in (
        "request.json", "closure.json", "runtime-diagnosis.json"))
    qual, request, closure, verdict = (data[path] for path in (qual_path, request_path, closure_path, verdict_path))
    spec = qual["binding"]
    _require(qual["instance_id"] == request["instance_id"] == closure["instance_id"] == verdict["instance_id"] == INSTANCE
             and request["position"] == closure["position"] == verdict["position"] == POSITION
             and spec["base_commit"] == verdict["public_scope"]["base_commit"] == row["base_commit"]
             and verdict["public_scope"]["statement_sha256"] == row["public_question_sha256"]
             and spec["repository"] == row["repository"] and spec == request["evaluator_binding"]
             and request["stock_receipt_sha256"] == EVIDENCE[qual_path]
             and qual["verified"] is qual["provider_called"] is False and qual["owned_absence"] == ABSENT
             and qual["base_target"] is None and qual["reference_target"] is True
             and qual["baseline_regression"] is qual["reference_regression"] is True,
             "source #62 lacks the exact unknown baseline and passing named reference qualification")
    for group, directory in (("stock", QUALIFICATION), ("probe", PROBE)):
        for mode, target, exit_code in (("base", None, 1), ("reference", True, 0)):
            path = f"{directory}/{mode}/receipt.json"
            control = data[path]
            counts, regressions = control["target_counts"], control["regression_counts"]
            _require(all(control[key] == value for key, value in verdict[group][mode].items())
                     and control["mode"] == mode and control["instance_id"] == INSTANCE
                     and control["base_commit"] == row["base_commit"] and control["platform_image"] == spec["platform_image"]
                     and control["local_platform_config_id"] == qual["image_id"]
                     and control["official_command_sha256"] == spec["command_sha256"] and control["official_parser"] == spec["parser"]
                     and control["owned_absence_verified"] is True and control["provider_called"] is False
                     and control["test_execution_witness"] is True and control["test_exit_code"] == exit_code
                     and control["target"] is target and control["regression"] is True and control["official_passed_match"] is False
                     and counts["expected"] == 68 and counts["failed"] == 0
                     and counts["passed"] == (68 if target else 0) and counts["unknown"] == (0 if target else 68)
                     and regressions["expected"] == regressions["passed"] == 72 and regressions["failed"] == regressions["unknown"] == 0,
                     "source #62 exact named outcomes or Go exits differ")
            if group == "stock":
                _require(request["stock_controls_sha256"][mode] == qual[f"{mode}_sha256"] == EVIDENCE[path],
                         "source #62 probe does not bind original stock controls")
            else:
                absence = closure["independent_owned_absence"][mode]
                _require(closure["artifacts"][f"{mode}/receipt.json"] == EVIDENCE[path] and absence["absent"] is True
                         and absence["name_exit"] == absence["name_matches"] == absence["owner_exit"] == absence["owner_matches"] == 0,
                         "source #62 independent diagnostic resource closure differs")
    witness = verdict["probe"]
    _require(request["score_mutation"] is False and request["provider_calls"] == request["downloads"] == 0
             and closure["provider_calls"] == closure["downloads"] == closure["shared_source_edits"] == closure["child_os_wait_exit"] == 0
             and closure["status"] == "SAME_IMAGE_GO_CAUSAL_PROBE_CLOSED" and closure["artifacts"]["request.json"] == EVIDENCE[request_path]
             and verdict["status"] == "STOCK_TARGET_UNQUALIFIED_GO_PACKAGE_BUILD_FAILURE_NO_EXACT_PUBLIC_CAUSE"
             and verdict["evidence"]["probe_closure"] == {"path": closure_path, "sha256": EVIDENCE[closure_path]}
             and verdict["provider_calls"] == verdict["downloads"] == verdict["production_source_edits"] == 0
             and verdict["formal_scores_changed"] is False
             and verdict["public_scope"]["direct_link_from_those_declarations_to_an_actual_build_failure"] is False
             and witness["exact_stock_partition_counts_and_exit_codes_reproduced"] is True
             and witness["compiler_detailed_cause_observed"] is False and witness["base_go_package_build_failed_count"] > 0
             and witness["baseline_exact_eligible_target_failure_count"] == witness["baseline_exact_expected_target_start_count"]
             == witness["baseline_exact_expected_target_terminal_count"] == 0
             and witness["reference_target_package_members_with_base_build_failed"] == 68,
             "source #62 independent probe does not justify baseline reclassification or infer a public cause")
    return qual, spec


def verified_record(manifest, manifest_sha, ledger):
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and ledger.parent.name == "vibemembench-online-20261124-001",
             "source #62 hold requires the active Vibe manifest and canonical ledger")
    row = manifest["rows"][POSITION - 1]
    _require(row["position"] == POSITION and row["phase"] == "history_source"
             and row["instance_id"] == INSTANCE and len(row["arms"]) == 1
             and row["arms"][0]["arm_id"] == ARM and row["arms"][0]["condition"] == "ACQUIRE_FRESH_HISTORY"
             and sum(len(old["arms"]) for old in manifest["rows"][:POSITION - 1]) == SLOT_INDEX,
             "source #62 is not at its exact source-only schedule slot #65")
    data = _load(ledger.parent)
    _verify_frontier(data, ledger)
    qual, spec = _verify_environment(data, row)
    _verify_alternate(data, qual, spec)
    return {"schema": SCHEMA, "benchmark": "vibemembench", "manifest_sha256": MANIFEST_SHA,
            "position": POSITION, "native_slot": SLOT_INDEX + 1, "arm_id": ARM, "instance_id": INSTANCE,
            "base_commit": row["base_commit"], "image_id": qual["image_id"], "evaluator_spec_sha256": spec["evaluator_spec_sha256"],
            "status": "not_executed_environment_unavailable", "reason": "go_package_build_target_unobserved_public_cause_unverified",
            "provider_calls": 0, "formal_dispatch_authorized": False, "bank_write": False,
            "evidence_sha256": EVIDENCE.copy()}
