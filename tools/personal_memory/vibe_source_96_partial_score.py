"""Continuation proof for the unchanged partial formal score at Vibe source #96."""

from hashlib import sha256
from pathlib import Path
import re

from tools.memory_rule_search.loop import digest, parse_json

from .vibe_source_95_evaluator_timeout import (
    BASE, EMPTY, FINISHED, HASH, MANIFEST_SHA, OWNED, PRIOR_HOLD_INDICES, PRIOR_HOLDS,
    PRIOR_STOPS as PREVIOUS_STOPS, _resource_paths,
)


POSITION = 96
SLOT_INDEX = 98
INSTANCE = "jlongster__prettier-383"
ARM_ID = f"vibemembench/{INSTANCE}/seed"
STOP = "unverified_target_score"
RECORD_NAME = "vibe-source-00096-protected-partial-score.json"
LOCAL_IMAGE = "sha256:e795b3fe134da9cf605fd4151fcaf11e33ac956d7a3b49a32e537fbd514aeb48"
PLATFORM_IMAGE = f"docker.io/swerebenchv2/jlongster-prettier@{LOCAL_IMAGE}"
ENVIRONMENT_SHA = "76fedeb9ae262af3e343e49ab7dbccec166076143cb784ae17b0d4c44f22fe84"
SOURCE = "native-001/arm-00099"
QUALIFICATION_ROOT = "preflight/runtime-qualification-039"
QUALIFICATION = f"{QUALIFICATION_ROOT}/{INSTANCE}"
CAMPAIGN_REQUEST = "campaign-023/request.json"
CAMPAIGN_TERMINAL = "campaign-023/closed.json"
CAMPAIGN_WAIT = "campaign-023-os-wait.json"
AUTHORITY = "campaign-023/task-00096/authorization.json"
AUTHORITY_SHA = "19211b8310e271f846304b572afffd032e79e097349871299e226a7e25019c8f"
REQUEST = f"{SOURCE}/request.json"
RESULT = f"{SOURCE}/result.json"
EVALUATION = f"{SOURCE}/evaluation/receipt.json"
AUDIT = "preflight/campaign-023-stopped-audit-001/closed.json"
AUDIT_SHA = "ad134677e0a316c8f8bfb5055a926af7ca7218bb8fe298f403b54362575d81ed"
FUTURE_STOCK = f"{QUALIFICATION_ROOT}/jlongster__prettier-396"
ROLE_FILES = {role: f"{SOURCE}/{role}.json" for role in ("applicability", "implementation", "review")}
RESOURCE_FILES = _resource_paths(QUALIFICATION, SOURCE)
PRIOR_STOPS = {
    **PREVIOUS_STOPS,
    "native-001/vibe-source-00095-protected-evaluator-timeout.json": "100ec76b0a775948717a717622daba28243112db57774e38b1c6f07e166de61d",
}
EVIDENCE = {
    CAMPAIGN_REQUEST: "c350f13bd11b9d1d7d4148c745963fe18ead5464afb50aa2f75b014097d91bb6",
    CAMPAIGN_TERMINAL: "534fbe0c905148448e90d26e05ce618a4d217e95d84d920e1cc0d0f7048c6ef4",
    CAMPAIGN_WAIT: "83ed70f2c6b3c567824c749c9a224d4edf34659391b83f283a4c02bd1a616b91",
    AUTHORITY: AUTHORITY_SHA,
    f"native-001/authorization-{AUTHORITY_SHA}.json": AUTHORITY_SHA,
    REQUEST: "3ab954832f9790f5fd33f1de30288cfafc7c24cf9ecabf240c014bb31fd42a6c",
    RESULT: "df55f043a28b1f4311cc23ce2e9fad694ce66c7ec3c2391a1b6ca4987532cc8f",
    EVALUATION: "c89e8e4bac6fca9d6c68afaae7b6f9c86ac6204b91206e34711f6636cae2b817",
    ROLE_FILES["applicability"]: "7c532f6e05eee74a49df446eb0b6179e50dc342d0512bd3f339c44971788eb87",
    ROLE_FILES["implementation"]: "3de84f2ef697c1f4ec94626407459dbffa1df80bbee428268ab99f6e01d3cadf",
    ROLE_FILES["review"]: "b3e98bee84dbcc926ae1ff9b96b60e7233a10261bfcdf5accb0d5330f0665384",
    f"{SOURCE}/checkout-request.json": "39066ec011020d9ba05f8ecb48fa030fac1cf350751e0ac2b8b291093b6691fe",
    f"{SOURCE}/checkout.json": "da9e87023a2665148dd32e2814a97e8e033cf5de273bf62efb187683e0a50d24",
    f"{SOURCE}/evaluation/container-request.json": "e937f54f6bdbb210b0487156a41b6a2007edc6297786907e74768e888ce57132",
    f"{SOURCE}/evaluation/container-cleanup.json": "7eb6dfd46a89cc6c098e8b1c5fff221d46cf26d9487d4f6d53f8bf1dd4eba89e",
    f"{QUALIFICATION}/qualification.json": "e0270c3e0eeaa6454e1189f1b929ee83f11767eb56c9045b34037883bc996f76",
    f"{QUALIFICATION}/checkout-request.json": "191b196b0a868b9ba8de18ba6d0bd006fe0588e9f4a30d8bd5a7cd7fdb463e4b",
    f"{QUALIFICATION}/checkout.json": "9da863cbfb4605c23a9712b60daab3dfe0fc77464daa022c5f3a78beeb92e446",
    f"{QUALIFICATION}/base/receipt.json": "bafb76e9b3195c81f52f3c67f9295295f56aa54de800303c0467ac417b52665a",
    f"{QUALIFICATION}/base/container-request.json": "6468adabd0712f4a490f313ed65569ecbd28f8adb64ec4b6c66a0e2a57e2f166",
    f"{QUALIFICATION}/base/container-cleanup.json": "bbd641c52a7d1f7b0c0f36d169f47c30755407c14430dba6d4943cebc7458926",
    f"{QUALIFICATION}/reference/receipt.json": "93dab1665c526dc84bd47d64a33c92c28fee02232444d1ceffd13d07a1fb8dc2",
    f"{QUALIFICATION}/reference/container-request.json": "bb507c5ec901d1f803af322bafb5b9a7bb520c6547e19b0cc295a28e49e33874",
    f"{QUALIFICATION}/reference/container-cleanup.json": "ffd615d6763a4aada3a834994c31ecf1979579d8a287515b35c1734e6d0fa4a3",
    f"{FUTURE_STOCK}/qualification.json": "52dc273827c0d78b543f801864c02869e6a46eb349ccf41b408dc830a863979d",
    f"{FUTURE_STOCK}/base/receipt.json": "ee86c5eb163d0939422a030a2b3490dd2fbcd9f90c0ce3719b6061e932911ea8",
    **PRIOR_STOPS,
    **PRIOR_HOLDS,
}
TARGET_COUNTS = {"passed": 1, "failed": 2, "unknown": 2, "expected": 5,
                 "duplicate_expected_names": 0, "verdict": "UNKNOWN"}
REGRESSION_COUNTS = {"passed": 663, "failed": 0, "unknown": 1, "expected": 664,
                     "duplicate_expected_names": 0, "verdict": "UNKNOWN"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(path, pin):
    _require(path.is_file() and path.resolve() == path and path.stat().st_size <= 1024 * 1024,
             "ordinary bounded Vibe source #96 evidence required")
    raw = path.read_bytes()
    _require(HASH.fullmatch(pin) and sha256(raw).hexdigest() == pin, "Vibe source #96 evidence commitment differs")
    doc = parse_json(raw)
    _require(type(doc) is dict, "Vibe source #96 evidence is not an object")
    return doc


def _verify_campaign(items, ledger):
    request, terminal, wait, authority = (items[path] for path in (CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT, AUTHORITY))
    _require(request["schema"] == terminal["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == terminal["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == terminal["manifest_sha256"] == authority["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == authority["ledger"] == str(ledger)
             and request["qualification_directory"] == authority["qualification_directory"] == str(ledger.parent / QUALIFICATION_ROOT)
             and request["previously_closed_arms"] == terminal["prev_closed_arms"] == 92
             and request["previously_accounted_schedule_arms"] == terminal["prev_accounted_schedule_arms"] == SLOT_INDEX
             and terminal["closed_arms"] == 93 and terminal["accounted_schedule_arms"] == SLOT_INDEX + 1
             and terminal["instance_id"] == INSTANCE and terminal["position"] == POSITION
             and terminal["phase"] == "dispatch" and terminal["status"] == STOP and terminal["pending_arm"] is None
             and request["pid"] == wait["pid"] == 57887 and wait["schema"] == "personal-memory/campaign-os-wait/v1"
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["request_sha256"] == EVIDENCE[CAMPAIGN_REQUEST] and wait["closed_sha256"] == EVIDENCE[CAMPAIGN_TERMINAL]
             and authority == items[f"native-001/authorization-{AUTHORITY_SHA}.json"]
             and authority["schema"] == "personal-memory/external-history-dispatch-authorization/v1"
             and authority["formal_dispatch_authorized"] is True and authority["provider"] == "codex"
             and authority["arm_ids"] == [ARM_ID] and authority["environment_sha256_by_instance"] == {INSTANCE: ENVIRONMENT_SHA},
             "Vibe source #96 campaign, authorization, or actual wait differs")


def _verify_native(items, root):
    request, result, evaluation = (items[path] for path in (REQUEST, RESULT, EVALUATION))
    env, formal, tree = request["environment"], result["formal"], result["candidate_tree_sha256"]
    qpath = f"{QUALIFICATION}/qualification.json"
    controls = items[qpath]
    _require(request["arm_id"] == result["arm_id"] == ARM_ID and request["manifest_sha256"] == MANIFEST_SHA
             and request["authorization_sha256"] == AUTHORITY_SHA and result["request_sha256"] == digest(request)
             and digest(env) == request["environment_sha256"] == ENVIRONMENT_SHA
             and env["controls_receipt_sha256"] == EVIDENCE[qpath]
             and env["instance_id"] == controls["instance_id"] == INSTANCE
             and env["base_commit"] == controls["binding"]["base_commit"] == BASE
             and env["image_id"] == controls["image_id"] == LOCAL_IMAGE
             and env["evaluator_spec_sha256"] == controls["binding"]["evaluator_spec_sha256"]
             and env["reference_target"] is controls["reference_target"] is controls["reference_regression"] is True
             and env["base_target"] is controls["base_target"] is controls["baseline_regression"] is None
             and env["isolated_controls"] is env["owned_controls_absent"] is controls["verified"] is True
             and controls["base_sha256"] == EVIDENCE[f"{QUALIFICATION}/base/receipt.json"]
             and controls["reference_sha256"] == EVIDENCE[f"{QUALIFICATION}/reference/receipt.json"]
             and controls["provider_called"] is False
             and len(request["offered_cards"]) == 9
             and all(card["repository"] == "jlongster/prettier" for card in request["offered_cards"])
             and result["stop"] == STOP and "solver_status" not in result
             and result["received_cards"] == {"implementation": [], "review": []}
             and all(result[key] is None for key in ("admission", "capture_unchanged", "selected_card", "written_card",
                                                     "cross_repository_code_evidence_sha256"))
             and result["checkout"] == {"image_id": LOCAL_IMAGE, "base_commit": BASE, "public_tree_sha256": env["base_tree_sha256"],
                                         "base_only": True, "owned_absence": True}
             and not any((root / SOURCE / name).exists() or (root / SOURCE / name).is_symlink()
                         for name in ("capture.json", "memory-card.json", "fault.json")),
             "Vibe source #96 does not match its protected already attempted arm")
    _require(HASH.fullmatch(tree) and formal == {
                 "candidate_tree_sha256": tree, "evaluator_spec_sha256": env["evaluator_spec_sha256"],
                 "image_id": LOCAL_IMAGE, "instance_id": INSTANCE, "mode": "candidate", "owned_absence": True,
                 "provider_called": False, "receipt_sha256": EVIDENCE[EVALUATION], "regression": None, "target": None,
             } and evaluation["instance_id"] == INSTANCE and evaluation["base_commit"] == BASE
             and evaluation["local_platform_config_id"] == LOCAL_IMAGE and evaluation["platform_image"] == PLATFORM_IMAGE
             and evaluation["mode"] == "candidate" and evaluation["candidate_tree_sha256"] == tree
             and evaluation["target"] is evaluation["regression"] is None and "reason" not in evaluation
             and evaluation["owned_absence_verified"] is True and evaluation["provider_called"] is False
             and evaluation["target_counts"] == TARGET_COUNTS and evaluation["regression_counts"] == REGRESSION_COUNTS
             and evaluation["test_exit_code"] == 1 and evaluation["test_execution_witness"] is True
             and evaluation["scoring_status"] == "PARSED_WITH_JEST18_REPORTER_WITNESS"
             and evaluation["official_parser"] == "parse_log_js_4"
             and evaluation["official_command_sha256"]
             == "cfaacb3723965234c533f41cd3d5792a9c3f7d53cb58d256fcbe6f0fa4a0224d"
             and evaluation["scoring_helper_sha256"]
             == "91c8a246dd6ad0bbbebea9a6986358c064f0adf493934b450cb5178cc2eb8ed6"
             and evaluation["test_output_transport"] == "jest18-bounded-separate-stderr-v1"
             and evaluation["test_output_transport_profile_position"] == POSITION
             and evaluation["test_output_transport_profile_sha256"]
             == "e4498a660fe9b205aa3701a9f88316032902e5bbc547fd403a5e6103fdbada5c"
             and evaluation["raw_test_log_sha256"] == evaluation["test_stderr_sha256"]
             and evaluation["test_stdout_sha256"] != evaluation["test_stderr_sha256"]
             and all(HASH.fullmatch(evaluation[f"test_{stream}_sha256"])
                     and type(evaluation[f"test_{stream}_bytes"]) is int and evaluation[f"test_{stream}_bytes"] > 0
                     for stream in ("stdout", "stderr"))
             and evaluation["owned_evaluator_cleanup"] == [items[RESOURCE_FILES[-1][2]]],
             "Vibe source #96 formal receipt is not the exact partial split-stream formal result")
    _require(set(result["roles"]) == set(ROLE_FILES), "Vibe source #96 expected original role roster")
    authority_model = items[AUTHORITY]["model"]
    threads = []
    for role, path in ROLE_FILES.items():
        terminal = items[path]
        _require(terminal == result["roles"][role] and terminal["role"] == role and terminal["provider"] == "codex"
                 and all(terminal[key] == value for key, value in authority_model.items())
                 and terminal["completed"] is terminal["stdin_submitted"] is terminal["owned_process_group_absent"] is True
                 and terminal["jsonl_complete"] is True and terminal["credit_observation"] == "not_observed"
                 and terminal["credit_terminal_error_count"] == terminal["provider_error_envelope_count"] == terminal["exit_code"] == 0
                 and all(terminal.get(key) is None for key in ("stop", "stop_cause", "original_stop_cause", "local_stop"))
                 and len(terminal["thread_sha256s"]) == 1 and HASH.fullmatch(terminal["thread_sha256s"][0])
                 and (role == "applicability" or terminal["memory_sha256"] == EMPTY),
                 "Vibe source #96 role completion, empty solver delivery, or credit observation differs")
        threads.append(terminal["thread_sha256s"][0])
    _require(len(set(threads)) == len(threads), "Vibe source #96 roles do not have separate recorded threads")
    return controls


def _resources(items, controls, paths, instance):
    resources = []
    empty = {"exit_code": 0, "matched_count": 0}
    for scope, path, cleanup in paths:
        request, terminal = items[path], items[cleanup]
        name, token = request["name"], request["token"]
        _require(OWNED.fullmatch(name) and re.fullmatch(r"[0-9a-f]{32}", token)
                 and name == terminal["name"] and terminal["absent"] is True
                 and request["instance_id"] == instance and request["base_commit"] == BASE
                 and request["network"] == "none"
                 and request["platform_image"] == controls["binding"]["platform_image"],
                 "Vibe source #96 resource is outside exact registration scope")
        resources.append({"scope": scope, "instance_id": instance, "name": name, "owner_token": token,
                          "exact_name": empty, "exact_owner_label": empty})
    _require(controls["names"] == [entry["name"] for entry in resources[:3]],
             "Vibe source #96 qualified names differ from the verified resources")
    return resources


def _verify_audit(items, resources):
    audit = items[AUDIT]
    prior = {str(position): sha for position, sha in zip((78, 80, 81, 95), PRIOR_STOPS.values(), strict=True)}
    _require(audit["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and audit["campaign_terminal_metadata"] == items[CAMPAIGN_TERMINAL]
             and audit["controller_os_wait"] == items[CAMPAIGN_WAIT]
             and audit["controller_pid_absent"] is True and audit["controller_ps_exit_code"] == 1
             and audit["controller_exec_session_id_reported_by_owner"] == 14823
             and audit["shared_credit_stop_receipt_exists"] is audit["frontier_native_request_exists"]
             is audit["frontier_authorization_exists"] is False
             and audit["first_unstarted_position"] == POSITION + 1 and audit["first_unstarted_slot"] == SLOT_INDEX + 2
             and audit["container_creations"] == audit["provider_calls"] == 0 and audit["sources_unchanged"] is True
             and audit["preserved_protected_attempted_receipts"] == prior
             and audit["preserved_unstarted_hold_receipt_count"] == len(PRIOR_HOLDS)
             and len({entry["name"] for entry in resources}) == len({entry["owner_token"] for entry in resources}) == 5
             and audit["independent_docker_query"] == {"status": "absent", "registered_count": 5,
                                                      "exact_query_count": 10, "resources": resources}
             and all(audit["evidence_sha256"].get(path) == pin for path, pin in EVIDENCE.items()),
             "Vibe source #96 independent stop, prior preservation, or scoped owned absence differs")
    _require(audit["typed_boundary"] == {"position": POSITION, "slot": SLOT_INDEX + 1, "stop": STOP,
                                         "stock_evaluator_reporter_witness_completed": True}
             and audit["new_aggregate"] == {"T": {"UNKNOWN": 1}, "R": {"UNKNOWN": 1},
                                            "cards_written": 0, "selected_arms": 0},
             "Vibe source #96 typed partial-score observation differs")
    _require(len(audit["new_scores"]) == 1, "Vibe source #96 expected one independently audited slot")
    score = audit["new_scores"][0]
    packets = score["actual_role_packet_sha256"]
    _require(score["position"] == POSITION and score["slot"] == SLOT_INDEX + 1 and score["instance_id"] == INSTANCE
             and score["T"] is score["R"] is None and score["stop"] == STOP
             and score["target_counts"] == TARGET_COUNTS and score["regression_counts"] == REGRESSION_COUNTS
             and score["test_execution_witness"] is True and score["receipt_sha256"] == EVIDENCE[EVALUATION]
             and score["offered_cards"] == 9 and score["selected_source"] is None and score["wrote_card"] is False
             and score["delivery"] == {"implementation": 0, "review": 0}
             and score["empty_packet_recomputed_from_public_projection"] is True
             and score["common_memory_payload_sha256"] == EMPTY
             and set(packets) == {"implementation", "review"} and all(HASH.fullmatch(pin) for pin in packets.values()),
             "Vibe source #96 independently assessed score or delivery differs")
    stock_path, baseline_path = f"{FUTURE_STOCK}/qualification.json", f"{FUTURE_STOCK}/base/receipt.json"
    stock, baseline = items[stock_path], items[baseline_path]
    _require(audit["untouched_future_q039_row99"] == {"native_slot102_unstarted": True, "stock_verified": False,
                "qualification_sha256": EVIDENCE[stock_path], "original_typed_evaluation_reason": "vibe_evaluation_timeout"}
             and stock["instance_id"] == baseline["instance_id"] == "jlongster__prettier-396"
             and stock["verified"] is stock["provider_called"] is False
             and stock["base_target"] is stock["baseline_regression"] is baseline["target"] is baseline["regression"] is None
             and stock["base_sha256"] == EVIDENCE[baseline_path] and baseline["reason"] == "vibe_evaluation_timeout",
             "Vibe source #96 archived #99 refusal evidence differs")


def verified_record(manifest, manifest_sha, ledger):
    """Validate the exact completed attempt's administrative proof, without scoring or rerunning."""
    ledger = Path(ledger).absolute()
    root = ledger.parent
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and root.name == "vibemembench-online-20261124-001"
             and ledger.resolve() == ledger, "protected partial score requires the exact Vibe ledger")
    slots = [(row, arm) for row in manifest["rows"] for arm in row["arms"]]
    row, arm = slots[SLOT_INDEX]
    _require(row["position"] == POSITION and row["instance_id"] == INSTANCE and row["phase"] == "history_source"
             and arm["arm_id"] == ARM_ID and arm["condition"] == "ACQUIRE_FRESH_HISTORY"
             and row["base_commit"] == BASE and row["repository"] == "jlongster/prettier"
             and slots[SLOT_INDEX + 1][0]["position"] == POSITION + 1,
             "protected partial score is outside the exact case and schedule slot")
    pins = {**EVIDENCE, AUDIT: AUDIT_SHA}
    items = {path: _read(root / path, pin) for path, pin in pins.items()}
    _verify_campaign(items, ledger)
    controls = _verify_native(items, root)
    _verify_audit(items, _resources(items, controls, RESOURCE_FILES, INSTANCE))
    return {
        "schema": "personal-memory/vibe-protected-attempt-continuation/v1",
        "manifest_sha256": MANIFEST_SHA, "instance_id": INSTANCE, "arm_id": ARM_ID,
        "position": POSITION, "slot": SLOT_INDEX + 1, "original_stop": STOP,
        "target": None, "regression": None, "written_card": None,
        "implementation_completed": True, "review_completed": True,
        "formal_evaluation_started": True, "formal_test_execution_witness": True, "formal_test_exit_code": 1,
        "observed_target_counts": TARGET_COUNTS.copy(), "observed_regression_counts": REGRESSION_COUNTS.copy(),
        "offered_prior_cards": 9, "implementation_delivered_cards": 0, "review_delivered_cards": 0,
        "credit_observation": "not_observed", "clean_budget_unknown": False,
        "rerun_authorized": False, "score_change_authorized": False,
        "scope": "permit_future_unstarted_arms_under_new_normal_authorization",
        "typed_assessment": "solver_completed_then_formal_partial_score_with_test_execution_witness",
        "evidence_sha256": pins,
    }
