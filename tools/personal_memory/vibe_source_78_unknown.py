"""Administrative continuation for the already attempted Vibe source row 78."""

from hashlib import sha256
from pathlib import Path
import re

from tools.memory_rule_search.loop import digest, parse_json


POSITION = 78
SLOT_INDEX = 80
INSTANCE = "jlongster__prettier-230"
ARM_ID = f"vibemembench/{INSTANCE}/seed"
STOP = "unverified_target_score"
FINISHED = "all_runnable_arms_attempted_with_protected_unknown"
RECORD_NAME = "vibe-source-00078-protected-unknown.json"
MANIFEST_SHA = "1e79b1fe4439708755fd2c23948cb4fb064d764e8903ecd61eec8adaa7752a63"
PRIOR_HOLD_INDICES = (25, 29, 39, 45, 52, 64)
BASE_COMMIT = "a4695b16f6001a681e631776b89d15f099f50bcd"
LOCAL_IMAGE = "sha256:5883e3094ff118bc2edb875a08649a047193311896d12f08e8697cd4bd1d6ab6"
PLATFORM_IMAGE = f"docker.io/swerebenchv2/jlongster-prettier@{LOCAL_IMAGE}"
PROFILE_SHA = "e4498a660fe9b205aa3701a9f88316032902e5bbc547fd403a5e6103fdbada5c"
COMMAND_SHA = "cfaacb3723965234c533f41cd3d5792a9c3f7d53cb58d256fcbe6f0fa4a0224d"
SCORER_SHA = "3d1c595e77549bed0524a1cdd796307998d3b3490b436546360e27b918840042"
SOURCE = "native-001/arm-00081"
QUALIFICATION_ROOT = "preflight/runtime-qualification-022"
QUALIFICATION = f"{QUALIFICATION_ROOT}/{INSTANCE}"
CAMPAIGN_REQUEST = "campaign-017/request.json"
CAMPAIGN_TERMINAL = "campaign-017/closed.json"
CAMPAIGN_WAIT = "campaign-017-os-wait.json"
AUTHORITY = "campaign-017/task-00078/authorization.json"
AUTHORITY_SHA = "855683f163b269bbffd41abc4e1722d18d35824d614d79330ffd107c94d7c398"
REQUEST = f"{SOURCE}/request.json"
RESULT = f"{SOURCE}/result.json"
FORMAL = f"{SOURCE}/evaluation/receipt.json"
AUDIT = "preflight/campaign-017-stopped-audit-001/closed.json"
AUDIT_SHA = "7900d5bb232dd7b09ed752f026f7eed4b264a07556e0776fd63604a494ff1bd2"
HASH = re.compile(r"[0-9a-f]{64}\Z")
OWNED = re.compile(r"aml-vibe-[0-9a-f]{32}\Z")
EMPTY = sha256(b"").hexdigest()
ABSENT = {"status": "absent", "present_names": [], "exit_code": 0}
EVIDENCE = {
    "native-001/vibe-source-00026-unavailable.json": "c6116fc0ffa32e52cbfc9a148368712780dcc6392964c647c1d7ce000a498239",
    "native-001/vibe-source-00030-unavailable.json": "f1f93e9524e6210284ffaabdf739016eab3f1bf118f52d86391fbcde354e2378",
    "native-001/vibe-source-00038-unavailable.json": "4850342c3d1c34f89e9d89f362a26f50c303ce4c00db418b5dac91b6fd1d988d",
    "native-001/vibe-source-00044-unavailable.json": "a7d9803d18d12c38fd25491087072fff9fec9c4d3b70dd5a6a03f321db17790a",
    "native-001/vibe-source-00051-unavailable.json": "e811bb1f8bff010508e933325489a06f40295da87b06c2a3a53fd60f026a3ed3",
    "native-001/vibe-source-00062-unavailable.json": "cd9ce70f805f2d3bbeb2b79a88979fb27f50cbdae7e953c0beb02c6811240c5e",
    CAMPAIGN_REQUEST: "c75c6ae311cad803a21944df91544a77239745a00ed7ed4004caaef8e17d4480",
    CAMPAIGN_TERMINAL: "53078a1a4f9c448c945fa770bd49c33e70001e81c5ce00da39df0b373ffe8f91",
    CAMPAIGN_WAIT: "7abdaf4be8f847173637986ab88252b7da4e8ce504cddde0366a49403fd499b6",
    AUTHORITY: AUTHORITY_SHA,
    f"native-001/authorization-{AUTHORITY_SHA}.json": AUTHORITY_SHA,
    REQUEST: "b5ce7e30bb9b959442a5863f6a35fc6894da4aa32cc6b7b77b833dd24e7acad0",
    RESULT: "d8f990ce6b9f5ddc3a69bfff083cdde71984d827e51799222bc96f011767606c",
    FORMAL: "64da17699ef2f1790b4551d44d1fc0f6363b908519b0316c6d5a7b08a0df0f62",
    f"{QUALIFICATION}/qualification.json": "b36c051ce5cedca1fdf03927e9f51b872946d5803ae1b6d71aa69b87178a1777",
    f"{SOURCE}/applicability.json": "e52bddf8ead83fc9cf916d0daac5155f8246352b5c113e62a166ac2a1962c9e5",
    f"{SOURCE}/implementation.json": "578e7a03586b7b640e322375913e2a181caa6dfe01d7e29f611670ebaff7a465",
    f"{SOURCE}/review.json": "7c9ee49092864d982101899140a69ef2fbaa3ed1512111b349bae75aa19c33f6",
    f"{SOURCE}/checkout-request.json": "49cd76515f4f53d11ae8cdd4e6fcc594a187809d9e1dfb35f4a766721cbc826e",
    f"{SOURCE}/checkout.json": "167d79b80d5849246c3c672acf94a573ba0ff4b773b627482f78e26d76afb0fe",
    f"{SOURCE}/evaluation/container-request.json": "2f7b38e9b5739d1176d8e3da978aff2b179ad6b7ceb9af873fc97618d58c5bb0",
    f"{SOURCE}/evaluation/container-cleanup.json": "697f9e1c93066b22762f85f350fcfe8deecaa10e7de44e1f1a52189200ed3dea",
    f"{QUALIFICATION}/checkout-request.json": "f2bb1b11c70f78daf8a48920d5fd2e6e1190d11d4177ac6d4298c5cbfb197a9e",
    f"{QUALIFICATION}/checkout.json": "4b39d1eb45dec5e8d60f1f6d47877ebc29ec6d97cacbb997ab308a4a1c1097e5",
    f"{QUALIFICATION}/base/container-request.json": "025bb9771464f41d347f41c38128c46909cdd72b5daf9cb59eec837cf68bafdc",
    f"{QUALIFICATION}/base/container-cleanup.json": "31d24b7183a90e108860a4575e0fc570a6dd8d494af0c5c4920afbe5ff022f9f",
    f"{QUALIFICATION}/reference/container-request.json": "7b7372c5bfe4cc694c6f0b54c0f5a9878247e824643b6ae6fc0603d3f6939b2e",
    f"{QUALIFICATION}/reference/container-cleanup.json": "dc5bbfae6d9d3386dc8eea07a1eb611144f4616ba5242b9d1d4becfecffa2fc0",
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(path, pin):
    _require(path.is_file() and path.resolve() == path and path.stat().st_size <= 1024 * 1024,
             "ordinary bounded Vibe source #78 evidence required")
    raw = path.read_bytes()
    _require(HASH.fullmatch(pin) and sha256(raw).hexdigest() == pin,
             "Vibe source #78 evidence commitment differs")
    result = parse_json(raw)
    _require(type(result) is dict, "Vibe source #78 evidence is not an object")
    return result


def _verify_campaign(items, ledger):
    request, terminal, wait, authority = (items[path] for path in (
        CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT, AUTHORITY))
    _require(request["schema"] == terminal["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == terminal["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == terminal["manifest_sha256"] == authority["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == authority["ledger"] == str(ledger)
             and request["qualification_directory"] == authority["qualification_directory"] == str(ledger.parent / QUALIFICATION_ROOT)
             and terminal["instance_id"] == INSTANCE and terminal["position"] == POSITION
             and request["previously_closed_arms"] == terminal["prev_closed_arms"] == 74
             and request["previously_accounted_schedule_arms"] == terminal["prev_accounted_schedule_arms"] == SLOT_INDEX
             and terminal["closed_arms"] == 75 and terminal["accounted_schedule_arms"] == SLOT_INDEX + 1
             and terminal["pending_arm"] is None and terminal["phase"] == "dispatch" and terminal["status"] == STOP
             and request["pid"] == wait["pid"] == 97733
             and wait["schema"] == "personal-memory/campaign-os-wait/v1"
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["request_sha256"] == EVIDENCE[CAMPAIGN_REQUEST] and wait["closed_sha256"] == EVIDENCE[CAMPAIGN_TERMINAL]
             and authority == items[f"native-001/authorization-{AUTHORITY_SHA}.json"]
             and authority["schema"] == "personal-memory/external-history-dispatch-authorization/v1"
             and authority["arm_ids"] == [ARM_ID] and authority["provider"] == "codex"
             and authority["formal_dispatch_authorized"] is True,
             "Vibe source #78 lacks its exact stopped campaign and real OS wait")


def _verify_attempt(items, root):
    request, result, formal, authority, qual = (items[path] for path in (
        REQUEST, RESULT, FORMAL, AUTHORITY, f"{QUALIFICATION}/qualification.json"))
    environment, evaluation = request["environment"], result["formal"]
    _require(request["arm_id"] == result["arm_id"] == ARM_ID
             and request["authorization_sha256"] == AUTHORITY_SHA
             and request["manifest_sha256"] == MANIFEST_SHA and result["request_sha256"] == digest(request)
             and request["environment_sha256"] == authority["environment_sha256_by_instance"][INSTANCE] == digest(environment)
             and environment["instance_id"] == qual["instance_id"] == INSTANCE
             and environment["base_commit"] == BASE_COMMIT and environment["image_id"] == qual["image_id"] == LOCAL_IMAGE
             and environment["controls_receipt_sha256"] == EVIDENCE[f"{QUALIFICATION}/qualification.json"]
             and qual["verified"] is True and qual["provider_called"] is False and qual["owned_absence"] == ABSENT
             and qual["base_target"] is qual["baseline_regression"] is None
             and qual["reference_target"] is qual["reference_regression"] is True
             and result["stop"] == STOP and result["written_card"] is result["admission"] is result["capture_unchanged"] is None
             and result["selected_card"] is None and result["received_cards"] == {"implementation": [], "review": []}
             and evaluation["receipt_sha256"] == EVIDENCE[FORMAL] and evaluation["instance_id"] == formal["instance_id"] == INSTANCE
             and evaluation["candidate_tree_sha256"] == formal["candidate_tree_sha256"] == result["candidate_tree_sha256"]
             and evaluation["image_id"] == formal["local_platform_config_id"] == LOCAL_IMAGE
             and evaluation["evaluator_spec_sha256"] == environment["evaluator_spec_sha256"]
             and evaluation["mode"] == formal["mode"] == "candidate"
             and formal["base_commit"] == BASE_COMMIT and formal["platform_image"] == PLATFORM_IMAGE
             and formal["provider_called"] is evaluation["provider_called"] is False
             and formal["owned_absence_verified"] is evaluation["owned_absence"] is True
             and formal["target"] is formal["regression"] is evaluation["target"] is evaluation["regression"] is None
             and formal["scoring_status"] == "JEST18_REPORTER_UNVERIFIED"
             and formal["target_counts"] == {"duplicate_expected_names": 0, "expected": 4, "failed": 0,
                                             "passed": 0, "unknown": 4, "verdict": "UNKNOWN"}
             and formal["regression_counts"] == {"duplicate_expected_names": 0, "expected": 636, "failed": 0,
                                                 "passed": 0, "unknown": 636, "verdict": "UNKNOWN"}
             and formal["test_execution_witness"] is True and formal["test_exit_code"] == 1
             and formal["test_output_transport"] == "jest18-bounded-separate-stderr-v1"
             and formal["test_output_transport_profile_sha256"] == PROFILE_SHA
             and formal["test_output_transport_profile_position"] == POSITION
             and formal["official_parser"] == "parse_log_js_4" and formal["official_command_sha256"] == COMMAND_SHA
             and formal["scoring_helper_sha256"] == SCORER_SHA
             and formal["raw_test_log_sha256"] == formal["test_stderr_sha256"]
             and not any((root / SOURCE / name).exists() or (root / SOURCE / name).is_symlink()
                         for name in ("memory-card.json", "capture.json", "fault.json")),
             "Vibe source #78 attempt does not retain the exact unverified candidate and empty writeback")
    roles = ("applicability", "implementation", "review")
    _require(set(result["roles"]) == set(roles), "Vibe source #78 has unexpected native roles")
    for role in roles:
        terminal = items[f"{SOURCE}/{role}.json"]
        _require(terminal == result["roles"][role] and terminal["role"] == role and terminal["provider"] == "codex"
                 and terminal["completed"] is terminal["stdin_submitted"] is terminal["owned_process_group_absent"] is True
                 and terminal["stop_cause"] is None and terminal["credit_observation"] == "not_observed"
                 and terminal["credit_terminal_error_count"] == terminal["provider_error_envelope_count"] == terminal["exit_code"] == 0
                 and (role == "applicability" or terminal["memory_sha256"] == EMPTY),
                 "Vibe source #78 does not have completed no-credit native roles")


def _resources(items):
    resources = []
    for scope, path, cleanup in (
        ("controls_checkout", f"{QUALIFICATION}/checkout-request.json", f"{QUALIFICATION}/checkout.json"),
        ("controls_base", f"{QUALIFICATION}/base/container-request.json", f"{QUALIFICATION}/base/container-cleanup.json"),
        ("controls_reference", f"{QUALIFICATION}/reference/container-request.json", f"{QUALIFICATION}/reference/container-cleanup.json"),
        ("candidate_checkout", f"{SOURCE}/checkout-request.json", f"{SOURCE}/checkout.json"),
        ("candidate_evaluation", f"{SOURCE}/evaluation/container-request.json", f"{SOURCE}/evaluation/container-cleanup.json"),
    ):
        resource, terminal = items[path], items[cleanup]
        name, token = resource["name"], resource["token"]
        _require(OWNED.fullmatch(name) and name == terminal["name"] and terminal["absent"] is True
                 and resource["instance_id"] == INSTANCE and resource["base_commit"] == BASE_COMMIT
                 and resource["network"] == "none" and re.fullmatch(r"[0-9a-f]{32}", token)
                 and resource["platform_image"] == PLATFORM_IMAGE,
                 "Vibe source #78 has an unbound container")
        query = {"exit_code": 0, "matched_count": 0}
        resources.append({"scope": scope, "name": name, "owner_token": token,
                          "exact_name": query, "exact_owner_label": query})
    _require(len({r["name"] for r in resources}) == len({r["owner_token"] for r in resources}) == 5,
             "Vibe source #78 exact ownership is incomplete")
    return resources


def _verify_audit(audit, items, resources):
    pins = audit["evidence_sha256"]
    qpath = f"{QUALIFICATION}/qualification.json"
    _require(audit["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and audit["campaign_terminal_metadata"] == items[CAMPAIGN_TERMINAL]
             and audit["controller_os_wait"] == items[CAMPAIGN_WAIT]
             and audit["controller_pid_absent"] is True and audit["controller_ps_exit_code"] == 1
             and audit["credit_stop_receipt_exists"] is audit["frontier_authorization_exists"]
             is audit["frontier_native_request_exists"] is False
             and audit["first_untouched_position"] == POSITION + 1
             and audit["first_untouched_arm_slot"] == SLOT_INDEX + 2
             and audit["audit_provider_calls"] == audit["audit_container_creations"] == 0
             and audit["current_source_sha256_match"] is True
             and audit["previous_native_role_credit_observation"] == "not_observed"
             and audit["independent_docker_query"] == {
                 "status": "absent", "scoped_resource_count": 5, "exact_query_count": 10, "resources": resources,
             }
             and all(pins.get(path) == pin for path, pin in EVIDENCE.items() if not path.endswith("-unavailable.json")),
             "Vibe source #78 lacks its independent audit of the actual wait, credit, and exact-owned absence")
    (observed,) = audit["new_scores"]
    formal = items[FORMAL]
    env = audit["qualified_environment_gate"]
    _require(observed["T"] is observed["R"] is None and observed["wrote_card"] is False
             and observed["arm_id"] == ARM_ID and observed["instance_id"] == INSTANCE
             and observed["slot"] == SLOT_INDEX + 1 and observed["position"] == POSITION
             and observed["scoring_status"] == formal["scoring_status"]
             and observed["target_counts"] == formal["target_counts"] and observed["regression_counts"] == formal["regression_counts"]
             and observed["test_execution_witness"] is True and observed["test_exit_code"] == formal["test_exit_code"]
             and observed["exact_empty_memory_packet_digests_verified"] is True
             and observed["selected_card_count"] == 0 and observed["delivery"] == {"implementation": 0, "review": 0}
             and observed["closed_role_receipt_sha256"] == {
                 role: EVIDENCE[f"{SOURCE}/{role}.json"] for role in ("applicability", "implementation", "review")
             }
             and env["exact_scope_gate_verified"] is True and env["baseline_t"] is env["baseline_r"] is None
             and env["reference_t"] is env["reference_r"] is True
             and env["authorization_sha256"] == AUTHORITY_SHA and env["controls_receipt_sha256"] == EVIDENCE[qpath]
             and env["environment_sha256"] == items[REQUEST]["environment_sha256"],
             "Vibe source #78 independent typed observation does not match the recorded candidate")


def verified_record(manifest, manifest_sha, ledger):
    """Read exact sealed metadata without provider, evaluator or Docker calls."""
    ledger = Path(ledger).absolute()
    root = ledger.parent
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and root.name == "vibemembench-online-20261124-001"
             and ledger.resolve() == ledger, "protected UNKNOWN requires the exact Vibe ledger")
    slots = [(row, arm) for row in manifest["rows"] for arm in row["arms"]]
    row, arm = slots[SLOT_INDEX]
    _require(row["position"] == POSITION and row["instance_id"] == INSTANCE and row["phase"] == "history_source"
             and arm["arm_id"] == ARM_ID and arm["condition"] == "ACQUIRE_FRESH_HISTORY"
             and row["base_commit"] == BASE_COMMIT and row["repository"] == "jlongster/prettier"
             and slots[SLOT_INDEX+1][0]["position"] == POSITION + 1,
             "protected UNKNOWN is outside the exact Vibe source and schedule slot")
    _require(isinstance(AUDIT, str) and isinstance(AUDIT_SHA, str) and HASH.fullmatch(AUDIT_SHA),
             "independent Vibe-017 typed closure is not pinned")
    pins = {**EVIDENCE, AUDIT: AUDIT_SHA}
    items = {path: _read(root / path, pin) for path, pin in pins.items()}
    _verify_campaign(items, ledger)
    _verify_attempt(items, root)
    _verify_audit(items[AUDIT], items, _resources(items))
    return {
        "schema": "personal-memory/vibe-protected-attempt-continuation/v1",
        "manifest_sha256": MANIFEST_SHA, "instance_id": INSTANCE, "arm_id": ARM_ID,
        "position": POSITION, "slot": SLOT_INDEX + 1, "original_stop": STOP,
        "target": None, "regression": None, "written_card": None,
        "rerun_authorized": False, "score_change_authorized": False,
        "scope": "permit_future_unstarted_arms_under_new_normal_authorization",
        "typed_assessment": "completed_roles_and_candidate_without_verified_target_or_regression",
        "evidence_sha256": pins,
    }
