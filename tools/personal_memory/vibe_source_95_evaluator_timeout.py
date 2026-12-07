"""Continuation proof for the unchanged evaluator timeout at Vibe source #95."""

from hashlib import sha256
from pathlib import Path
import re

from tools.memory_rule_search.loop import digest, parse_json

from .vibe_source_78_unknown import FINISHED, MANIFEST_SHA, PRIOR_HOLD_INDICES


POSITION = 95
SLOT_INDEX = 97
INSTANCE = "jlongster__prettier-388"
ARM_ID = f"vibemembench/{INSTANCE}/seed"
STOP = "unverified_target_score"
REASON = "vibe_evaluation_timeout"
RECORD_NAME = "vibe-source-00095-protected-evaluator-timeout.json"
BASE = "e31203f4bfca6d878228309643390be784b6ae32"
LOCAL_IMAGE = "sha256:6c571789c19199f549eec33fc029d083484fe686fb29620e8665dad14f05c16e"
PLATFORM_IMAGE = f"docker.io/swerebenchv2/jlongster-prettier@{LOCAL_IMAGE}"
ENVIRONMENT_SHA = "fff987168aacddc9d72d8b28b89904fd1bc355b34bbfc6c7f2989e31d3b5cb8c"
SOURCE = "native-001/arm-00098"
QUALIFICATION_ROOT = "preflight/runtime-qualification-036"
QUALIFICATION = f"{QUALIFICATION_ROOT}/{INSTANCE}"
CAMPAIGN_REQUEST = "campaign-022/request.json"
CAMPAIGN_TERMINAL = "campaign-022/closed.json"
CAMPAIGN_WAIT = "campaign-022-os-wait.json"
AUTHORITY = "campaign-022/task-00095/authorization.json"
AUTHORITY_SHA = "b97eacaae48c0805000e2ac6f67f705a2d12815a9016bdae1f3856ed6c6d2b11"
REQUEST = f"{SOURCE}/request.json"
RESULT = f"{SOURCE}/result.json"
EVALUATION = f"{SOURCE}/evaluation/receipt.json"
PREDECESSOR_INSTANCE = "jlongster__prettier-389"
PREDECESSOR_SOURCE = "native-001/arm-00097"
PREDECESSOR_RESULT = f"{PREDECESSOR_SOURCE}/result.json"
PREDECESSOR_QUALIFICATION = f"{QUALIFICATION_ROOT}/{PREDECESSOR_INSTANCE}"
PREDECESSOR_EVALUATION = f"{PREDECESSOR_SOURCE}/evaluation/receipt.json"
AUDIT = "preflight/campaign-022-stopped-audit-001/closed.json"
AUDIT_SHA = "4a7dc2350eda4a87319c15a31b3983535f1e5f6da73683a750f443a1edb59729"
ROLE_FILES = {role: f"{SOURCE}/{role}.json" for role in ("applicability", "implementation", "review")}
def _resource_paths(qualification, source):
    return (
        ("controls_checkout", f"{qualification}/checkout-request.json", f"{qualification}/checkout.json"),
        ("controls_base", f"{qualification}/base/container-request.json", f"{qualification}/base/container-cleanup.json"),
        ("controls_reference", f"{qualification}/reference/container-request.json", f"{qualification}/reference/container-cleanup.json"),
        ("candidate_checkout", f"{source}/checkout-request.json", f"{source}/checkout.json"),
        ("candidate_evaluation", f"{source}/evaluation/container-request.json", f"{source}/evaluation/container-cleanup.json"),
    )


RESOURCE_FILES = _resource_paths(QUALIFICATION, SOURCE)
PREDECESSOR_RESOURCE_FILES = _resource_paths(PREDECESSOR_QUALIFICATION, PREDECESSOR_SOURCE)
PRIOR_STOPS = {
    "native-001/vibe-source-00078-protected-unknown.json": "141d37f8493ed676c28423f6614c79e0671f6e53e814473a99c90df5e01eadbc",
    "native-001/vibe-source-00080-protected-unknown.json": "be764f7b7bdbd69f4b635cfa2dbf308093a1990a585e0facbb3da16f8de15149",
    "native-001/vibe-source-00081-protected-deadline.json": "22da028fabccb434ee818fc075d8ea3fc2d9100efa9c8adddf7e4a0fc867586f",
}
PRIOR_HOLDS = {
    "native-001/vibe-source-00026-unavailable.json": "c6116fc0ffa32e52cbfc9a148368712780dcc6392964c647c1d7ce000a498239",
    "native-001/vibe-source-00030-unavailable.json": "f1f93e9524e6210284ffaabdf739016eab3f1bf118f52d86391fbcde354e2378",
    "native-001/vibe-source-00038-unavailable.json": "4850342c3d1c34f89e9d89f362a26f50c303ce4c00db418b5dac91b6fd1d988d",
    "native-001/vibe-source-00044-unavailable.json": "a7d9803d18d12c38fd25491087072fff9fec9c4d3b70dd5a6a03f321db17790a",
    "native-001/vibe-source-00051-unavailable.json": "e811bb1f8bff010508e933325489a06f40295da87b06c2a3a53fd60f026a3ed3",
    "native-001/vibe-source-00062-unavailable.json": "cd9ce70f805f2d3bbeb2b79a88979fb27f50cbdae7e953c0beb02c6811240c5e",
}
EVIDENCE = {
    CAMPAIGN_REQUEST: "836ee27f26a33b81384d0edb4ff578d8053e4ef7e4e72b6b8b0a18be5d92f0f1",
    CAMPAIGN_TERMINAL: "1c367713183842b6c47469146f72776b4a04c4d768397ca4105ab1f335f9a9c5",
    CAMPAIGN_WAIT: "406cd7c6de0dcda18e7523735419fbe58b22fc2ea2c8b77ab23dcbdb4fa56fc6",
    AUTHORITY: AUTHORITY_SHA,
    f"native-001/authorization-{AUTHORITY_SHA}.json": AUTHORITY_SHA,
    REQUEST: "0a89ca4745634f1608dc5a1307fbc73ac3808ac87b27169a829b49654c0516e8",
    RESULT: "6a8e5e37afc2360729a4120d8f5cc60e4cc667f17a12f7b66e81fe8e7ad33fee",
    EVALUATION: "15237300d36f28ee87de03938ad63681b631d0eaad5769b6dc6f53ea2487f47b",
    PREDECESSOR_RESULT: "9f5f4630d4762de8dcdcf5fd8cf2b84f1df42b4da85993864007cafe7966e520",
    ROLE_FILES["applicability"]: "d5069daad6b7d0c6e7b0ff0d216c5d7d6c8a08ba62056820eb9ab168cd3c1091",
    ROLE_FILES["implementation"]: "578241aeca45e58d9d3e853dd71fc293c707a587483560e9456751875cc0f71f",
    ROLE_FILES["review"]: "adef35369e3d679beb4ea4a3ad1aedee98b4cede52ad6e258eae0432b455e572",
    f"{SOURCE}/checkout-request.json": "a00e357bb5c7dda1bcd3c090d66c9fa84ceffc79be9ea8555889f5df95368b68",
    f"{SOURCE}/checkout.json": "60de96eb9f93f52db1605dc1eb72c6c6552c88484f84d02e0e26ce04fcb3012e",
    f"{SOURCE}/evaluation/container-request.json": "0782e0f02cc015d348754cad490c7f993b3bce6696df3dac149863e4e8971004",
    f"{SOURCE}/evaluation/container-cleanup.json": "8c50bbeffb878edead00654203cd02b96f77ce9177a8b94fe5e718c54940b067",
    f"{QUALIFICATION}/qualification.json": "59e734ce08c50482739ba6c2475740cf846ae8ec0efe2124e82b140328c8bef6",
    f"{QUALIFICATION}/checkout-request.json": "2dec28694e375dbe697d64beb9137f99e5e9958c9d4d0a104b11b148c7254dd2",
    f"{QUALIFICATION}/checkout.json": "90d807e41af7661e829f10290d0a33afa10ffc1df672333c8be74a59780a87bb",
    f"{QUALIFICATION}/base/receipt.json": "96c644e8d2dfd100efd532e9efe5467c9ae66fc64e4c3083a95e06facda8b845",
    f"{QUALIFICATION}/base/container-request.json": "40ef83d07cbe2b4a8635e6c4d71f88258248f50d9f3755fb38c43aead7c95903",
    f"{QUALIFICATION}/base/container-cleanup.json": "509f2dd88142fc492b5339f6a5c74a30666ed34af6396cfb0ee5be9d06e87cfb",
    f"{QUALIFICATION}/reference/receipt.json": "265983e27e2445354faf1a6e6bd4c5e1d902a687fe6d629fde45fd08465c2b06",
    f"{QUALIFICATION}/reference/container-request.json": "28e506446af6d32f3ad8c166bd2a07ad1f953da968cf676102986cb98a5d6f19",
    f"{QUALIFICATION}/reference/container-cleanup.json": "6e85e2ec67ebea42dc7afe6a8ada5b870da68bce31799773c3f5e62b222810f4",
    **PRIOR_STOPS,
    **PRIOR_HOLDS,
}
HASH = re.compile(r"[0-9a-f]{64}\Z")
OWNED = re.compile(r"aml-vibe-[0-9a-f]{32}\Z")
EMPTY = sha256(b"").hexdigest()


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(path, pin):
    _require(path.is_file() and path.resolve() == path and path.stat().st_size <= 1024 * 1024,
             "ordinary bounded Vibe source #95 evidence required")
    raw = path.read_bytes()
    _require(HASH.fullmatch(pin) and sha256(raw).hexdigest() == pin,
             "Vibe source #95 evidence commitment differs")
    doc = parse_json(raw)
    _require(type(doc) is dict, "Vibe source #95 evidence is not an object")
    return doc


def _verify_campaign(items, ledger):
    request, terminal, wait, authority = (items[path] for path in (CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT, AUTHORITY))
    _require(request["schema"] == terminal["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == terminal["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == terminal["manifest_sha256"] == authority["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == authority["ledger"] == str(ledger)
             and request["qualification_directory"] == authority["qualification_directory"] == str(ledger.parent / QUALIFICATION_ROOT)
             and request["previously_closed_arms"] == terminal["prev_closed_arms"] == 90
             and request["previously_accounted_schedule_arms"] == terminal["prev_accounted_schedule_arms"] == SLOT_INDEX - 1
             and terminal["closed_arms"] == 92 and terminal["accounted_schedule_arms"] == SLOT_INDEX + 1
             and terminal["instance_id"] == INSTANCE and terminal["position"] == POSITION
             and terminal["phase"] == "dispatch" and terminal["status"] == STOP and terminal["pending_arm"] is None
             and request["pid"] == wait["pid"] == 46967 and wait["schema"] == "personal-memory/campaign-os-wait/v1"
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["request_sha256"] == EVIDENCE[CAMPAIGN_REQUEST] and wait["closed_sha256"] == EVIDENCE[CAMPAIGN_TERMINAL]
             and authority == items[f"native-001/authorization-{AUTHORITY_SHA}.json"]
             and authority["schema"] == "personal-memory/external-history-dispatch-authorization/v1"
             and authority["formal_dispatch_authorized"] is True and authority["provider"] == "codex"
             and authority["arm_ids"] == [ARM_ID] and authority["environment_sha256_by_instance"] == {INSTANCE: ENVIRONMENT_SHA},
             "Vibe source #95 real campaign, native authorization, or wait differs")
    previous = items[PREDECESSOR_RESULT]
    _require(previous["arm_id"] == f"vibemembench/{PREDECESSOR_INSTANCE}/seed"
             and previous["stop"] is None and previous["formal"]["target"] is False
             and previous["formal"]["regression"] is previous["written_card"] is None,
             "Vibe source #94 predecessor outcome differs")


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
             "Vibe source #95 does not match its protected already attempted arm")
    _require(HASH.fullmatch(tree) and formal == {
                 "candidate_tree_sha256": tree, "evaluator_spec_sha256": env["evaluator_spec_sha256"],
                 "image_id": LOCAL_IMAGE, "instance_id": INSTANCE, "mode": "candidate", "owned_absence": True,
                 "provider_called": False, "receipt_sha256": EVIDENCE[EVALUATION], "regression": None, "target": None,
             } and evaluation["instance_id"] == INSTANCE and evaluation["base_commit"] == BASE
             and evaluation["local_platform_config_id"] == LOCAL_IMAGE and evaluation["platform_image"] == PLATFORM_IMAGE
             and evaluation["mode"] == "candidate" and evaluation["candidate_tree_sha256"] == tree
             and evaluation["reason"] == REASON and evaluation["target"] is evaluation["regression"] is None
             and evaluation["owned_absence_verified"] is True and evaluation["provider_called"] is False
             and not any(key in evaluation for key in ("test_exit_code", "test_execution_witness",
                                                        "test_stdout_sha256", "test_stderr_sha256"))
             and evaluation["owned_evaluator_cleanup"] == [items[RESOURCE_FILES[-1][2]]],
             "Vibe source #95 formal receipt is not the exact unscored evaluator timeout")
    _require(set(result["roles"]) == set(ROLE_FILES), "Vibe source #95 expected original role roster")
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
                 "Vibe source #95 role completion, empty solver delivery, or credit observation differs")
        threads.append(terminal["thread_sha256s"][0])
    _require(len(set(threads)) == len(threads), "Vibe source #95 roles do not have separate recorded threads")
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
                 "Vibe source #95 resource is outside exact registration scope")
        resources.append({"scope": scope, "instance_id": instance, "name": name, "owner_token": token,
                          "exact_name": empty, "exact_owner_label": empty})
    _require(controls["names"] == [entry["name"] for entry in resources[:3]],
             "Vibe source #95 qualified names differ from the verified resources")
    return resources


def _verify_audit(items, resources):
    audit = items[AUDIT]
    prior = {str(position): sha for position, sha in zip((78, 80, 81), PRIOR_STOPS.values(), strict=True)}
    _require(audit["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and audit["campaign_terminal_metadata"] == items[CAMPAIGN_TERMINAL]
             and audit["controller_os_wait"] == items[CAMPAIGN_WAIT]
             and audit["controller_pid_absent"] is True and audit["controller_ps_exit_code"] == 1
             and audit["controller_exec_session_id_reported_by_owner"] == 74506
             and audit["shared_credit_stop_receipt_exists"] is audit["frontier_native_request_exists"]
             is audit["frontier_authorization_exists"] is False
             and audit["first_unstarted_position"] == POSITION + 1 and audit["first_unstarted_slot"] == SLOT_INDEX + 2
             and audit["container_creations"] == audit["provider_calls"] == 0 and audit["sources_unchanged"] is True
             and audit["preserved_protected_attempted_receipts"] == prior
             and audit["preserved_unstarted_hold_receipt_count"] == len(PRIOR_HOLDS)
             and len({entry["name"] for entry in resources}) == len({entry["owner_token"] for entry in resources}) == 10
             and audit["independent_docker_query"] == {"status": "absent", "registered_count": 10,
                                                      "exact_query_count": 20, "resources": resources}
             and all(audit["evidence_sha256"].get(path) == pin for path, pin in EVIDENCE.items()),
             "Vibe source #95 independent stop, prior preservation, or scoped owned absence differs")
    _require(audit["typed_boundary"] == {"position": POSITION, "slot": SLOT_INDEX + 1, "reason": REASON,
                                         "inference_of_native_budget_or_cause": False,
                                         "native_implementation_and_review_closed": True}
             and audit["new_aggregate"] == {"T": {"FAIL": 1, "UNKNOWN": 1}, "R": {"UNKNOWN": 2},
                                            "cards_written": 0, "selected_arms": 0},
             "Vibe source #95 typed evaluator timeout and observed outcomes differ")
    _require(len(audit["new_scores"]) == 2, "Vibe source #95 expected two independently audited slots")
    for score, position, instance, outcome, cause, result, receipt in (
        (audit["new_scores"][0], POSITION - 1, PREDECESSOR_INSTANCE, False, None, PREDECESSOR_RESULT, PREDECESSOR_EVALUATION),
        (audit["new_scores"][1], POSITION, INSTANCE, None, REASON, RESULT, EVALUATION),
    ):
        packets = score["actual_role_packet_sha256"]
        _require(score["position"] == position and score["slot"] == position + 3 and score["instance_id"] == instance
                 and score["T"] is outcome and score["R"] is None
                 and score["offered_cards"] == 9 and score["selected_source"] is None and score["wrote_card"] is False
                 and score["delivery"] == {"implementation": 0, "review": 0}
                 and score["empty_packet_recomputed_from_public_projection"] is True
                 and score["common_memory_payload_sha256"] == EMPTY
                 and set(packets) == {"implementation", "review"} and all(HASH.fullmatch(pin) for pin in packets.values())
                 and score["evaluation_reason_categorical"] == cause and score["stop"] == items[result]["stop"]
                 and score["receipt_sha256"] == items[result]["formal"]["receipt_sha256"]
                 == audit["evidence_sha256"][receipt],
                 "Vibe source #95 independently assessed score or delivery differs")


def verified_record(manifest, manifest_sha, ledger):
    """Replay the exact stopped arm's administrative metadata without executing it."""
    ledger = Path(ledger).absolute()
    root = ledger.parent
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and root.name == "vibemembench-online-20261124-001"
             and ledger.resolve() == ledger, "protected evaluator timeout requires the exact Vibe ledger")
    slots = [(row, arm) for row in manifest["rows"] for arm in row["arms"]]
    row, arm = slots[SLOT_INDEX]
    _require(row["position"] == POSITION and row["instance_id"] == INSTANCE and row["phase"] == "history_source"
             and arm["arm_id"] == ARM_ID and arm["condition"] == "ACQUIRE_FRESH_HISTORY"
             and row["base_commit"] == BASE and row["repository"] == "jlongster/prettier"
             and slots[SLOT_INDEX + 1][0]["position"] == POSITION + 1,
             "protected evaluator timeout is outside the exact case and schedule slot")
    audit = _read(root / AUDIT, AUDIT_SHA)
    earlier = [f"{PREDECESSOR_QUALIFICATION}/qualification.json", PREDECESSOR_EVALUATION]
    earlier.extend(path for _, request, cleanup in PREDECESSOR_RESOURCE_FILES for path in (request, cleanup))
    pins = {**EVIDENCE, **{path: audit["evidence_sha256"][path] for path in earlier}, AUDIT: AUDIT_SHA}
    items = {path: _read(root / path, pin) for path, pin in pins.items() if path != AUDIT}
    items[AUDIT] = audit
    _verify_campaign(items, ledger)
    controls = _verify_native(items, root)
    predecessor_controls = items[earlier[0]]
    predecessor_eval = items[PREDECESSOR_EVALUATION]
    _require(predecessor_controls["verified"] is True and predecessor_controls["instance_id"] == PREDECESSOR_INSTANCE
             and predecessor_eval["target"] is False and predecessor_eval["regression"] is None
             and predecessor_eval["instance_id"] == PREDECESSOR_INSTANCE,
             "Vibe source #94 original score or environment differs")
    resources = _resources(items, predecessor_controls, PREDECESSOR_RESOURCE_FILES, PREDECESSOR_INSTANCE)
    resources.extend(_resources(items, controls, RESOURCE_FILES, INSTANCE))
    _verify_audit(items, resources)
    return {
        "schema": "personal-memory/vibe-protected-attempt-continuation/v1",
        "manifest_sha256": MANIFEST_SHA, "instance_id": INSTANCE, "arm_id": ARM_ID,
        "position": POSITION, "slot": SLOT_INDEX + 1, "original_stop": STOP,
        "target": None, "regression": None, "written_card": None,
        "implementation_completed": True, "review_completed": True,
        "formal_evaluation_started": True, "formal_evaluator_reason": REASON,
        "offered_prior_cards": 9, "implementation_delivered_cards": 0, "review_delivered_cards": 0,
        "credit_observation": "not_observed", "clean_budget_unknown": False,
        "rerun_authorized": False, "score_change_authorized": False,
        "scope": "permit_future_unstarted_arms_under_new_normal_authorization",
        "typed_assessment": "solver_completed_then_formal_evaluator_timeout",
        "evidence_sha256": pins,
    }
