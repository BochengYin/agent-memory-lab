"""One exact attempted-UNKNOWN disposition for Vibe #100's preserved review stop."""

from hashlib import sha256
from pathlib import Path
import re

from tools.memory_rule_search.loop import digest, parse_json

from .vibe_source_26_hold import ABSENT, MANIFEST_SHA, _require
from .vibe_source_78_unknown import FINISHED
from .vibe_source_95_evaluator_timeout import _resource_paths
from .vibe_source_99_hold import PRIOR_HOLD_INDICES as EARLIER_HOLDS, PRIOR_HOLDS as EARLIER_HOLD_PINS, PRIOR_STOPS


POSITION = 100
SLOT_INDEX = 102
INSTANCE = "jlongster__prettier-397"
ARM_ID = f"vibemembench/{INSTANCE}/seed"
STOP = "native_failure_unclassified"
RECORD_NAME = "vibe-source-00100-protected-review-unknown.json"
BASE = "fac5cd0801a80fbf46c03e1d1d8f4c5839e4fb25"
IMAGE = "sha256:5f1c78ea8c3c834437b5a3be69290295a8ec720f4d65bf1c6d0e876a2b8a18a7"
ENVIRONMENT_SHA = "1c06f1a4878c45a1e38cd02ffb14bf9c1c325c856b304828ae9bdc1b0aaeea03"
MEMORY_SHA = "23524f349e0952b9883df8575501ab3befafbf81305ca3a1c0b2971f719c52fb"
SOURCE_INSTANCE = "jlongster__prettier-345"
CARD_SHA = "62cdf1a281fa727e0fcec886ec95b43f84b4a29b7adc79ec274fcd30d4989544"
CAUSE = "not_retained_in_canonical_role_receipt"
QUALIFICATION_ROOT = "preflight/runtime-qualification-045"
QUALIFICATION = f"{QUALIFICATION_ROOT}/{INSTANCE}"
SOURCE = "native-001/arm-00103"
CAMPAIGN_REQUEST = "campaign-026/request.json"
CAMPAIGN_TERMINAL = "campaign-026/closed.json"
CAMPAIGN_WAIT = "campaign-026-os-wait.json"
CAMPAIGN_IMAGE = "campaign-026/task-00100/image.json"
AUTHORITY = "campaign-026/task-00100/authorization.json"
AUTHORITY_SHA = "d6a1149d7be9fc29e3701c2bab1b2e7553ad0fe9b8b8c92d38d4d7c283fe4a8d"
REQUEST = f"{SOURCE}/request.json"
RESULT = f"{SOURCE}/result.json"
AUDIT = "preflight/campaign-026-stopped-audit-001/closed.json"
AUDIT_SHA = "77932d4eecda3f6fdab7e39fde84d9f938af013a9241c746f8930f2ef399192a"
ROLE_FILES = {role: f"{SOURCE}/{role}.json" for role in ("applicability", "implementation", "review")}
RESOURCE_FILES = _resource_paths(QUALIFICATION, SOURCE)[:4]
PRIOR_HOLD_INDICES = (*EARLIER_HOLDS, 101)
PRIOR_HOLDS = {
    **EARLIER_HOLD_PINS,
    "native-001/vibe-source-00099-unavailable.json": "c6baffdb3f176a0ab86148814c341cbdc5149cb2b5c5f9a0630a87358e0ce6dc",
}
EVIDENCE = {
    CAMPAIGN_REQUEST: "002ddf61dd95bc46397871185b16fee637624142a855a5e3670470c030d6386e",
    CAMPAIGN_TERMINAL: "68a779954a90a07a114020c8e903a9e43a98429555ca7f7ebe2c9d0dadd44d40",
    CAMPAIGN_WAIT: "7fe2e0b00fab6c36fc998cab5b0e1b4bced26e3f8ae9fe94fc9db205c39157d3",
    CAMPAIGN_IMAGE: "72259842891cd4b9dc17a45d3bf469fa640b6e3dd5a6a0db634b0563bb3d4844",
    AUTHORITY: AUTHORITY_SHA,
    f"native-001/authorization-{AUTHORITY_SHA}.json": AUTHORITY_SHA,
    REQUEST: "2606e0e789fbc79bfc87430d2dc9f3f95230c7c8b7ff530bedf225e22c64613c",
    RESULT: "bc568b65da189ecc509a2de9c0456c922a4d0a334e32fc4b9f56f221f3b60be8",
    ROLE_FILES["applicability"]: "29bb4b9be30840b842e0b6f84152645e47002f734a654d42d2c972e82b6fc6c3",
    ROLE_FILES["implementation"]: "303385de14a109b81d6477325b08c5440fea36cf203923e67e073c0cb070e770",
    ROLE_FILES["review"]: "c920ce4542541fe7f662fb543eaf2de895c87f13ad37f3fb9f8957e91f595ef3",
    f"{SOURCE}/checkout-request.json": "5346714481a84c0d18c8998e7177ef4cabe7c0ae25061a19ef16bc11876bc2fb",
    f"{SOURCE}/checkout.json": "7ef5832eac57f0c537dce2fe55385b4aa2103a96cc97a8474f5ff7972c52b7a6",
    f"{QUALIFICATION}/qualification.json": "1ce3661fc7ccf6f8052b0ebe205481c9ba8db99b1fc745af48d6354b0ffd6c3b",
    f"{QUALIFICATION}/checkout-request.json": "7510353113e97c6692ef8d2f68163a2b9f38142865c14355e76d8c79b3fbe40e",
    f"{QUALIFICATION}/checkout.json": "e0d09eabb3585114669952623a1e7070c05c17e5f7eb59319a1074aa1aec7d05",
    f"{QUALIFICATION}/base/receipt.json": "fc9779528af0c137df0165bb0c7f8e9bf35b6e4135a65ad15c57279936704bff",
    f"{QUALIFICATION}/base/container-request.json": "ca1b85274e81c1b39d28b2aea09dab39e7baece4a8767d87b0505e838fb10ec3",
    f"{QUALIFICATION}/base/container-cleanup.json": "df354eabad9cb7004ca073e6218aebd54e8ce6dd02bad93d0957b7f47936ad59",
    f"{QUALIFICATION}/reference/receipt.json": "5deb88a90eb7a4274c3d716070811442c547521a014668a088815c7ef57f28c3",
    f"{QUALIFICATION}/reference/container-request.json": "d10500480464c6f3355beedf74a487fbb709cc2961d721358c709b0213d6ce73",
    f"{QUALIFICATION}/reference/container-cleanup.json": "071864c7730e7dddcda2679e7981d5143937b47ed417fbffe4d185f8e1851ee9",
    "native-001/vibe-source-00099-unavailable.json": PRIOR_HOLDS["native-001/vibe-source-00099-unavailable.json"],
}


def _read(root, relative, expected):
    path = root / relative
    _require(path.is_relative_to(root) and ".." not in path.parts and path.resolve() == path
             and path.is_file() and path.stat().st_size <= 1024 * 1024, "ordinary bounded Vibe source #100 metadata required")
    raw = path.read_bytes()
    _require(sha256(raw).hexdigest() == expected, "Vibe source #100 evidence commitment differs")
    document = parse_json(raw)
    _require(type(document) is dict, "Vibe source #100 evidence must be an object")
    return document


def _verify_campaign(items, ledger):
    request, terminal, wait, authority, image = (items[path] for path in (
        CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT, AUTHORITY, CAMPAIGN_IMAGE))
    _require(request["schema"] == terminal["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == terminal["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == terminal["manifest_sha256"] == authority["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == authority["ledger"] == str(ledger)
             and request["qualification_directory"] == authority["qualification_directory"] == str(ledger.parent / QUALIFICATION_ROOT)
             and request["previously_closed_arms"] == terminal["prev_closed_arms"] == 95
             and request["previously_accounted_schedule_arms"] == terminal["prev_accounted_schedule_arms"] == SLOT_INDEX
             and terminal["closed_arms"] == 96 and terminal["accounted_schedule_arms"] == SLOT_INDEX + 1
             and terminal["instance_id"] == INSTANCE and terminal["position"] == POSITION
             and terminal["phase"] == "dispatch" and terminal["status"] == STOP and terminal["pending_arm"] is None
             and request["pid"] == wait["pid"] == 80463 and wait["schema"] == "personal-memory/campaign-os-wait/v1"
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["request_sha256"] == EVIDENCE[CAMPAIGN_REQUEST] and wait["closed_sha256"] == EVIDENCE[CAMPAIGN_TERMINAL]
             and authority == items[f"native-001/authorization-{AUTHORITY_SHA}.json"]
             and authority["schema"] == "personal-memory/external-history-dispatch-authorization/v1"
             and authority["formal_dispatch_authorized"] is True and authority["provider"] == "codex"
             and authority["arm_ids"] == [ARM_ID] and authority["environment_sha256_by_instance"] == {INSTANCE: ENVIRONMENT_SHA}
             and image["instance_id"] == INSTANCE and image["image_id"] == IMAGE
             and image["status"] == "verified" and image["cached_before"] is True
             and image["pull_exit"] is None and image["provider_called"] is False,
             "Vibe source #100 authentic campaign, scope, image or wait differs")


def _verify_native(items, root):
    request, result = items[REQUEST], items[RESULT]
    env, selected = request["environment"], result["selected_card"]
    qpath = f"{QUALIFICATION}/qualification.json"
    controls = items[qpath]
    _require(request["arm_id"] == result["arm_id"] == ARM_ID and request["manifest_sha256"] == MANIFEST_SHA
             and request["authorization_sha256"] == AUTHORITY_SHA and result["request_sha256"] == digest(request)
             and digest(env) == request["environment_sha256"] == ENVIRONMENT_SHA
             and env["controls_receipt_sha256"] == EVIDENCE[qpath]
             and env["instance_id"] == controls["instance_id"] == INSTANCE
             and env["base_commit"] == controls["binding"]["base_commit"] == BASE
             and env["image_id"] == controls["image_id"] == IMAGE
             and env["evaluator_spec_sha256"] == controls["binding"]["evaluator_spec_sha256"]
             and env["base_target"] is controls["base_target"] is False
             and env["reference_target"] is controls["reference_target"] is controls["reference_regression"] is True
             and env["isolated_controls"] is env["owned_controls_absent"] is controls["verified"] is True
             and controls["owned_absence"] == ABSENT and controls["provider_called"] is False
             and controls["base_sha256"] == EVIDENCE[f"{QUALIFICATION}/base/receipt.json"]
             and controls["reference_sha256"] == EVIDENCE[f"{QUALIFICATION}/reference/receipt.json"]
             and result["checkout"] == {"image_id": IMAGE, "base_commit": BASE, "public_tree_sha256": env["base_tree_sha256"],
                                         "base_only": True, "owned_absence": True}
             and len(request["offered_cards"]) == 10 and request["offered_cards"].count(selected) == 1
             and selected["instance_id"] == SOURCE_INSTANCE and selected["repository"] == "jlongster/prettier"
             and selected["card_sha256"] == CARD_SHA and result["received_cards"] == {"implementation": [selected], "review": [selected]}
             and result["stop"] == STOP and "solver_status" not in result and set(result["roles"]) == set(ROLE_FILES)
             and all(result[key] is None for key in ("formal", "candidate_tree_sha256", "admission", "capture_unchanged",
                                                     "written_card", "cross_repository_code_evidence_sha256"))
             and not any((root / SOURCE / name).exists() or (root / SOURCE / name).is_symlink()
                         for name in ("evaluation", "capture.json", "memory-card.json", "fault.json")),
             "Vibe source #100 attempted scope, exact two-role delivery or absence of formal scoring differs")
    role_model = items[AUTHORITY]["model"]
    threads = []
    for role, path in ROLE_FILES.items():
        terminal = items[path]
        failed = role == "review"
        events = terminal["events"]
        _require(terminal == result["roles"][role] and terminal["role"] == role and terminal["provider"] == "codex"
                 and all(terminal[key] == value for key, value in role_model.items())
                 and terminal["stdin_submitted"] is terminal["owned_process_group_absent"] is terminal["jsonl_complete"] is True
                 and terminal["credit_observation"] == "not_observed" and terminal["credit_terminal_error_count"] == 0
                 and terminal["completed"] is (not failed) and terminal["exit_code"] == int(failed)
                 and terminal["stop_cause"] == (STOP if failed else None)
                 and terminal.get("original_stop_cause") == (STOP if failed else None)
                 and terminal["stop"] is terminal["local_stop"] is None
                 and terminal["provider_error_envelope_count"] == (2 if failed else 0)
                 and events["error"] == events["turn.failed"] == int(failed)
                 and events["turn.completed"] == int(not failed) and events["thread.started"] == 1
                 and len(terminal["thread_sha256s"]) == 1 and re.fullmatch(r"[0-9a-f]{64}", terminal["thread_sha256s"][0])
                 and (role == "applicability" or terminal["memory_sha256"] == MEMORY_SHA),
                 "Vibe source #100 original submitted or reaped role, event count or credit observation differs")
        threads.append(terminal["thread_sha256s"][0])
    _require(len(set(threads)) == len(threads), "Vibe source #100 native roles did not have separate recorded threads")
    return controls


def _verify_audit(items, controls):
    audit = items[AUDIT]
    resources = []
    empty = {"exit_code": 0, "matched_count": 0}
    for scope, registration, cleanup in RESOURCE_FILES:
        request, closed = items[registration], items[cleanup]
        name, owner = request["name"], request["token"]
        _require(request["instance_id"] == INSTANCE and request["base_commit"] == BASE and request["network"] == "none"
                 and request["platform_image"] == controls["binding"]["platform_image"]
                 and re.fullmatch(r"aml-vibe-[0-9a-f]{32}", name) and re.fullmatch(r"[0-9a-f]{32}", owner)
                 and name == closed["name"] and closed["absent"] is True,
                 "Vibe source #100 exact registered owned resource differs")
        resources.append({"scope": scope, "instance_id": INSTANCE, "name": name, "owner_token": owner,
                          "exact_name": empty, "exact_owner_label": empty})
    _require(controls["names"] == [entry["name"] for entry in resources[:3]]
             and len({entry["name"] for entry in resources}) == len({entry["owner_token"] for entry in resources}) == 4
             and audit["independent_docker_query"] == {"status": "absent", "registered_count": 4,
                                                      "exact_query_count": 8, "resources": resources}
             and audit["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and audit["campaign_terminal_metadata"] == items[CAMPAIGN_TERMINAL]
             and audit["controller_os_wait"] == items[CAMPAIGN_WAIT]
             and audit["controller_pid_absent"] is True and audit["controller_ps_exit_code"] == 1
             and audit["controller_exec_session_id_reported_by_owner"] == 77328
             and audit["shared_credit_stop_receipt_exists"] is audit["frontier_native_request_exists"]
             is audit["frontier_authorization_exists"] is False
             and audit["first_unstarted_position"] == POSITION + 1 and audit["first_unstarted_slot"] == SLOT_INDEX + 2
             and audit["preserved_protected_attempted_receipt_count"] == len(PRIOR_STOPS)
             and audit["preserved_unstarted_hold_receipt_count"] == len(PRIOR_HOLDS)
             and all(audit["evidence_sha256"].get(path) == pin for path, pin in EVIDENCE.items()),
             "Vibe source #100 independent stop, owned closure, or historical protection differs")
    _require(audit["new_scores"] == [{"position": POSITION, "slot": SLOT_INDEX + 1, "instance_id": INSTANCE,
                 "T": None, "R": None, "cause_beyond_typed_stop": CAUSE, "credit_confirmed": False,
                 "delivery": {"implementation": 1, "review": 1}, "formal_evaluation_started": False, "native_stop": STOP,
                 "received_card_sha256": CARD_SHA, "review_credit_envelopes": 0, "review_error_envelopes": 2,
                 "review_exit": 1, "role_with_unclassified_stop": "review", "source_instance_id": SOURCE_INSTANCE,
                 "wrote_card": False}], "Vibe source #100 independent unclassified review and delivery observation differs")


def verified_record(manifest, manifest_sha, ledger):
    """Validate only the exact already attempted arm, without classifying its unknown cause."""
    ledger = Path(ledger).absolute()
    root = ledger.parent
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and root.name == "vibemembench-online-20261124-001"
             and ledger.resolve() == ledger, "source #100 review protection requires the exact Vibe ledger")
    slots = [(row, arm) for row in manifest["rows"] for arm in row["arms"]]
    row, arm = slots[SLOT_INDEX]
    _require(row["position"] == POSITION and row["instance_id"] == INSTANCE and row["phase"] == "history_source"
             and arm["arm_id"] == ARM_ID and arm["condition"] == "ACQUIRE_FRESH_HISTORY"
             and row["base_commit"] == BASE and row["repository"] == "jlongster/prettier"
             and slots[SLOT_INDEX + 1][0]["position"] == POSITION + 1,
             "source #100 review protection is outside its exact scheduled arm")
    pins = {**EVIDENCE, **PRIOR_STOPS, **PRIOR_HOLDS, AUDIT: AUDIT_SHA}
    items = {path: _read(root, path, pin) for path, pin in pins.items()}
    _verify_campaign(items, ledger)
    controls = _verify_native(items, root)
    _verify_audit(items, controls)
    return {"schema": "personal-memory/vibe-protected-attempt-continuation/v1",
            "manifest_sha256": MANIFEST_SHA, "instance_id": INSTANCE, "arm_id": ARM_ID,
            "position": POSITION, "slot": SLOT_INDEX + 1, "original_stop": STOP,
            "target": None, "regression": None, "written_card": None,
            "implementation_completed": True, "review_completed": False, "review_submitted_and_reaped": True,
            "review_exit": 1, "review_error_envelopes": 2, "review_credit_envelopes": 0,
            "underlying_cause": CAUSE, "credit_observation": "not_observed", "clean_budget_unknown": False,
            "offered_prior_cards": 10, "implementation_delivered_cards": 1, "review_delivered_cards": 1,
            "received_card_sha256": CARD_SHA, "source_instance_id": SOURCE_INSTANCE,
            "formal_evaluation_started": False, "capture_started": False,
            "rerun_authorized": False, "score_change_authorized": False,
            "scope": "permit_future_unstarted_arms_under_new_normal_authorization",
            "typed_assessment": "review_unclassified_after_complete_input_and_reap_no_formal_evaluation",
            "evidence_sha256": pins}
