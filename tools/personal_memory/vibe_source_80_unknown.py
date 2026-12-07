"""Administrative continuation for the already attempted Vibe source row 80."""

from hashlib import sha256
from pathlib import Path
import re

from tools.memory_rule_search.loop import digest, parse_json


POSITION = 80
SLOT_INDEX = 82
INSTANCE = "jlongster__prettier-229"
ARM_ID = f"vibemembench/{INSTANCE}/seed"
STOP = "unverified_target_score"
FINISHED = "all_runnable_arms_attempted_with_protected_unknown"
RECORD_NAME = "vibe-source-00080-protected-unknown.json"
MANIFEST_SHA = "1e79b1fe4439708755fd2c23948cb4fb064d764e8903ecd61eec8adaa7752a63"
PRIOR_HOLD_INDICES = (25, 29, 39, 45, 52, 64)
BASE_COMMIT = "a4695b16f6001a681e631776b89d15f099f50bcd"
LOCAL_IMAGE = "sha256:2e0397037865b95fd0b0a2bf0494473b292c3fbdb0d419470960bedf42ce066a"
PLATFORM_IMAGE = f"docker.io/swerebenchv2/jlongster-prettier@{LOCAL_IMAGE}"
PROFILE_SHA = "e4498a660fe9b205aa3701a9f88316032902e5bbc547fd403a5e6103fdbada5c"
COMMAND_SHA = "cfaacb3723965234c533f41cd3d5792a9c3f7d53cb58d256fcbe6f0fa4a0224d"
SCORER_SHA = "91c8a246dd6ad0bbbebea9a6986358c064f0adf493934b450cb5178cc2eb8ed6"
SOURCE = "native-001/arm-00083"
QUALIFICATION_ROOT = "preflight/runtime-qualification-025"
QUALIFICATION = f"{QUALIFICATION_ROOT}/{INSTANCE}"
CAMPAIGN_REQUEST = "campaign-019/request.json"
CAMPAIGN_TERMINAL = "campaign-019/closed.json"
CAMPAIGN_WAIT = "campaign-019-os-wait.json"
AUTHORITY = "campaign-019/task-00080/authorization.json"
AUTHORITY_SHA = "1939040f930ec3cc06a2fdde5843ed99e9d61127039ab54d0b328754eeca75e4"
REQUEST = f"{SOURCE}/request.json"
RESULT = f"{SOURCE}/result.json"
FORMAL = f"{SOURCE}/evaluation/receipt.json"
AUDIT = "preflight/campaign-019-stopped-audit-001/closed.json"
AUDIT_SHA = "6dd4fb209c22c23d5084e6dc9186b77e92f86615b8037ab98c9c81041bd777eb"
HASH = re.compile(r"[0-9a-f]{64}\Z")
OWNED = re.compile(r"aml-vibe-[0-9a-f]{32}\Z")
EMPTY = sha256(b"").hexdigest()
ABSENT = {"status": "absent", "present_names": [], "exit_code": 0}
EVIDENCE = {
    "campaign-019-os-wait.json": "32058fc688ff8f5dd56071ed5522c55cdda300a8ddd46ea609f5ecfa43093215",
    "campaign-019/closed.json": "1c244c176c95d9aff2f5a2074a57f12403dd3514573565942356bcbd3fa8ed6a",
    "campaign-019/request.json": "481ca48ae8fb62a4a222bc10310383bcb038f205b19733153013bfcd9d7f1f99",
    "campaign-019/task-00080/authorization.json": "1939040f930ec3cc06a2fdde5843ed99e9d61127039ab54d0b328754eeca75e4",
    "native-001/arm-00082/result.json": "3ed997273babcd92bc3706e1ff66aeb9c356bb1cc8f1acd5c5a210995323955a",
    "native-001/arm-00083/applicability.json": "36cdba714dba94afd1f7b895b8ac24e1d66ee3029d2f484ef6f2e769aae82cd4",
    "native-001/arm-00083/checkout-request.json": "90cee2fd5086b217970ab474f2d1c97b65a587d7f31ff23086fc2eba90744fe6",
    "native-001/arm-00083/checkout.json": "a6d05ead322756165495589fed6c50a63e46f03984aa4d0d21ed99d5cdbeeb6a",
    "native-001/arm-00083/evaluation/container-cleanup.json": "316ea876fbfa83315f549f0dd7d75a6e89e51591a06d1e41deb70af71deb82fa",
    "native-001/arm-00083/evaluation/container-request.json": "540e0342834fd9c5125fccf748d94901cf589060844437a180411b85a0cc3731",
    "native-001/arm-00083/evaluation/receipt.json": "1e87de264eaf52bf9a8aab5a956f55e43ec43bc5f0ba4565a93382aeda2a9201",
    "native-001/arm-00083/implementation.json": "3f5c6cfce7676ab3563604473cba9f3c38608da462c0923bf7efe54ab99ce5ea",
    "native-001/arm-00083/request.json": "109884285da30cb100dcbef99a2936adbf2f2186e005eff5e804f93ab8c35fba",
    "native-001/arm-00083/result.json": "86cd55fbbdbcbffb859aee6c802037ba92d85741f4fe9d32ec84f482fb7094bf",
    "native-001/arm-00083/review.json": "1e20702c85a398f207d01baad2cac4d76e7fe147494d70bed0dc6dd0f3560562",
    "native-001/authorization-1939040f930ec3cc06a2fdde5843ed99e9d61127039ab54d0b328754eeca75e4.json": "1939040f930ec3cc06a2fdde5843ed99e9d61127039ab54d0b328754eeca75e4",
    "native-001/vibe-source-00026-unavailable.json": "c6116fc0ffa32e52cbfc9a148368712780dcc6392964c647c1d7ce000a498239",
    "native-001/vibe-source-00030-unavailable.json": "f1f93e9524e6210284ffaabdf739016eab3f1bf118f52d86391fbcde354e2378",
    "native-001/vibe-source-00038-unavailable.json": "4850342c3d1c34f89e9d89f362a26f50c303ce4c00db418b5dac91b6fd1d988d",
    "native-001/vibe-source-00044-unavailable.json": "a7d9803d18d12c38fd25491087072fff9fec9c4d3b70dd5a6a03f321db17790a",
    "native-001/vibe-source-00051-unavailable.json": "e811bb1f8bff010508e933325489a06f40295da87b06c2a3a53fd60f026a3ed3",
    "native-001/vibe-source-00062-unavailable.json": "cd9ce70f805f2d3bbeb2b79a88979fb27f50cbdae7e953c0beb02c6811240c5e",
    "native-001/vibe-source-00078-protected-unknown.json": "141d37f8493ed676c28423f6614c79e0671f6e53e814473a99c90df5e01eadbc",
    "preflight/runtime-qualification-025/jlongster__prettier-229/base/container-cleanup.json": "8055556cbf6a5fc3494eb8db92ab1892a53a129822f2051e689009b56132becc",
    "preflight/runtime-qualification-025/jlongster__prettier-229/base/container-request.json": "9c924b5a95f45730e4646f8bcf2339fb741f1a8956fcb79cfc4f0648a72dff27",
    "preflight/runtime-qualification-025/jlongster__prettier-229/base/receipt.json": "c42253721da6049f4a9f128faef29a8dced844d22b510409c3a00ce214758b4e",
    "preflight/runtime-qualification-025/jlongster__prettier-229/checkout-request.json": "8a7d7f6f06c71dcd3d0767cfcabcfb488773e950a60bdaf98171a61babb76aff",
    "preflight/runtime-qualification-025/jlongster__prettier-229/checkout.json": "770ade0b84b51809b97c22c135e8b08ec9543d21c6d0206a43dba9fd9c53ed87",
    "preflight/runtime-qualification-025/jlongster__prettier-229/qualification.json": "ce010ed82e0399dd6d0fe26b8b72f4c0cd111c6f1199cea396c889538a73bc4e",
    "preflight/runtime-qualification-025/jlongster__prettier-229/reference/container-cleanup.json": "4142765f7dde471d47b14a9874df5f0a20fff6308742d30362d50eb8702e1563",
    "preflight/runtime-qualification-025/jlongster__prettier-229/reference/container-request.json": "409a98522bf40915475a9d3ba0307e29c00626034283a5ed7d2bf55187cab686",
    "preflight/runtime-qualification-025/jlongster__prettier-229/reference/receipt.json": "9deaa6b420229cb67b00e55bef1e1591e51ce51db11aeafe7084e93edb1a5202",
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(path, pin):
    _require(path.is_file() and path.resolve() == path and path.stat().st_size <= 1024 * 1024,
             "ordinary bounded Vibe source #80 evidence required")
    raw = path.read_bytes()
    _require(HASH.fullmatch(pin) and sha256(raw).hexdigest() == pin,
             "Vibe source #80 evidence commitment differs")
    result = parse_json(raw)
    _require(type(result) is dict, "Vibe source #80 evidence is not an object")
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
             and request["previously_closed_arms"] == terminal["prev_closed_arms"] == 76
             and request["previously_accounted_schedule_arms"] == terminal["prev_accounted_schedule_arms"] == SLOT_INDEX
             and terminal["closed_arms"] == 77 and terminal["accounted_schedule_arms"] == SLOT_INDEX + 1
             and terminal["pending_arm"] is None and terminal["phase"] == "dispatch" and terminal["status"] == STOP
             and request["pid"] == wait["pid"] == 7980
             and wait["schema"] == "personal-memory/campaign-os-wait/v1"
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["request_sha256"] == EVIDENCE[CAMPAIGN_REQUEST] and wait["closed_sha256"] == EVIDENCE[CAMPAIGN_TERMINAL]
             and authority == items[f"native-001/authorization-{AUTHORITY_SHA}.json"]
             and authority["schema"] == "personal-memory/external-history-dispatch-authorization/v1"
             and authority["arm_ids"] == [ARM_ID] and authority["provider"] == "codex"
             and authority["formal_dispatch_authorized"] is True,
             "Vibe source #80 lacks its exact stopped campaign and real OS wait")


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
             and len(request["offered_cards"]) == 4
             and all(card["repository"] == "jlongster/prettier" for card in request["offered_cards"])
             and evaluation["receipt_sha256"] == EVIDENCE[FORMAL] and evaluation["instance_id"] == formal["instance_id"] == INSTANCE
             and evaluation["candidate_tree_sha256"] == formal["candidate_tree_sha256"] == result["candidate_tree_sha256"]
             and evaluation["image_id"] == formal["local_platform_config_id"] == LOCAL_IMAGE
             and evaluation["evaluator_spec_sha256"] == environment["evaluator_spec_sha256"]
             and evaluation["mode"] == formal["mode"] == "candidate"
             and formal["base_commit"] == BASE_COMMIT and formal["platform_image"] == PLATFORM_IMAGE
             and formal["provider_called"] is evaluation["provider_called"] is False
             and formal["owned_absence_verified"] is evaluation["owned_absence"] is True
             and formal["target"] is formal["regression"] is evaluation["target"] is evaluation["regression"] is None
             and formal["scoring_status"] == "PARSED_WITH_JEST18_REPORTER_WITNESS"
             and formal["target_counts"] == {"duplicate_expected_names": 0, "expected": 6, "failed": 4,
                                             "passed": 0, "unknown": 2, "verdict": "UNKNOWN"}
             and formal["regression_counts"] == {"duplicate_expected_names": 0, "expected": 636, "failed": 0,
                                                 "passed": 635, "unknown": 1, "verdict": "UNKNOWN"}
             and formal["test_execution_witness"] is True and formal["test_exit_code"] == 1
             and formal["test_output_transport"] == "jest18-bounded-separate-stderr-v1"
             and formal["test_output_transport_profile_sha256"] == PROFILE_SHA
             and formal["test_output_transport_profile_position"] == POSITION
             and formal["official_parser"] == "parse_log_js_4" and formal["official_command_sha256"] == COMMAND_SHA
             and formal["scoring_helper_sha256"] == SCORER_SHA
             and formal["raw_test_log_sha256"] == formal["test_stderr_sha256"]
             and not any((root / SOURCE / name).exists() or (root / SOURCE / name).is_symlink()
                         for name in ("memory-card.json", "capture.json", "fault.json")),
             "Vibe source #80 attempt does not retain the exact unverified candidate and empty writeback")
    base, reference = (items[f"{QUALIFICATION}/{mode}/receipt.json"] for mode in ("base", "reference"))
    _require(qual["base_sha256"] == EVIDENCE[f"{QUALIFICATION}/base/receipt.json"]
             and qual["reference_sha256"] == EVIDENCE[f"{QUALIFICATION}/reference/receipt.json"]
             and base["target"] is base["regression"] is None
             and base["target_counts"] == formal["target_counts"] and base["regression_counts"] == formal["regression_counts"]
             and reference["target"] is reference["regression"] is True
             and reference["target_counts"]["passed"] == 6 and reference["regression_counts"]["passed"] == 636
             and all(control["test_execution_witness"] is control["owned_absence_verified"] is True
                     and control["provider_called"] is False for control in (base, reference)),
             "Vibe source #80 control receipts do not retain the sealed scope")
    after_v78 = items["native-001/arm-00082/result.json"]
    prior_clearance = items["native-001/vibe-source-00078-protected-unknown.json"]
    _require(prior_clearance["slot"] == 81 and prior_clearance["original_stop"] == STOP
             and prior_clearance["target"] is prior_clearance["regression"] is prior_clearance["written_card"] is None
             and after_v78["arm_id"] == "vibemembench/jlongster__prettier-236/seed"
             and after_v78["stop"] is None and after_v78["formal"]["target"] is after_v78["formal"]["regression"] is True
             and after_v78["written_card"]["instance_id"] == "jlongster__prettier-236",
             "Vibe prior #78 departure or #79 actual score differs")
    roles = ("applicability", "implementation", "review")
    _require(set(result["roles"]) == set(roles), "Vibe source #80 has unexpected native roles")
    for role in roles:
        terminal = items[f"{SOURCE}/{role}.json"]
        _require(terminal == result["roles"][role] and terminal["role"] == role and terminal["provider"] == "codex"
                 and terminal["completed"] is terminal["stdin_submitted"] is terminal["owned_process_group_absent"] is True
                 and terminal["stop_cause"] is None and terminal["credit_observation"] == "not_observed"
                 and terminal["credit_terminal_error_count"] == terminal["provider_error_envelope_count"] == terminal["exit_code"] == 0
                 and (role == "applicability" or terminal["memory_sha256"] == EMPTY),
                 "Vibe source #80 does not have completed no-credit native roles")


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
                 "Vibe source #80 has an unbound container")
        query = {"exit_code": 0, "matched_count": 0}
        resources.append({"scope": scope, "name": name, "owner_token": token,
                          "exact_name": query, "exact_owner_label": query})
    _require(len({r["name"] for r in resources}) == len({r["owner_token"] for r in resources}) == 5,
             "Vibe source #80 exact ownership is incomplete")
    return resources


def _verify_audit(audit, items, resources):
    pins = audit["evidence_sha256"]
    qpath = f"{QUALIFICATION}/qualification.json"
    _require(audit["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and audit["campaign_terminal_metadata"] == items[CAMPAIGN_TERMINAL]
             and audit["controller_os_wait"] == items[CAMPAIGN_WAIT]
             and audit["controller_pid_absent"] is True and audit["controller_ps_exit_code"] == 1
             and audit["controller_exec_session_id_reported_by_owner"] == 40805
             and audit["prior_78_protected_unknown_unchanged"] is audit["prior_79_executed_result_unchanged"]
             is audit["prior_six_unstarted_hold_receipts_and_slot_absence_verified"] is True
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
             and all(pins.get(path) == pin for path, pin in EVIDENCE.items()),
             "Vibe source #80 lacks its independent audit of the actual wait, credit, and exact-owned absence")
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
             and observed["offered_earlier_admitted_same_repository_cards"] == 4
             and observed["source_slots_verified"] == [73, 77, 78, 82]
             and observed["closed_role_receipt_sha256"] == {
                 role: EVIDENCE[f"{SOURCE}/{role}.json"] for role in ("applicability", "implementation", "review")
             }
             and env["exact_scope_gate_verified"] is True and env["baseline_t"] is env["baseline_r"] is None
             and env["reference_t"] is env["reference_r"] is True
             and env["authorization_sha256"] == AUTHORITY_SHA and env["controls_receipt_sha256"] == EVIDENCE[qpath]
             and env["environment_sha256"] == items[REQUEST]["environment_sha256"]
             == "8687577c62b25cfb1a75eb98ae65265762cdfb12f1a757a2c9556fc92a5d7013"
             and env["prior_named_target_failures_with_overall_t_unknown"] == 4,
             "Vibe source #80 independent typed observation does not match the recorded candidate")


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
             "independent Vibe-019 typed closure is not pinned")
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
        "typed_assessment": "completed_roles_and_partial_candidate_counts_with_unverified_target_and_regression",
        "evidence_sha256": pins,
    }
