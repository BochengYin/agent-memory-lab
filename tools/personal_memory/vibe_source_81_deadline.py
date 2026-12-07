"""Exact disposition for the non-clean deadline at Vibe source #81."""

from hashlib import sha256
from pathlib import Path
import re

from tools.memory_rule_search.loop import digest, parse_json

from .vibe_source_78_unknown import FINISHED, MANIFEST_SHA, PRIOR_HOLD_INDICES


POSITION = 81
SLOT_INDEX = 83
INSTANCE = "jlongster__prettier-249"
ARM_ID = f"vibemembench/{INSTANCE}/seed"
STOP = "deadline"
RECORD_NAME = "vibe-source-00081-protected-deadline.json"
BASE = "1c8414e894bced6633309015035acc7796402539"
LOCAL_IMAGE = "sha256:95157d5f43fbc1fcba44cb09301cb22ebd77014adefcd78a467e12154232461e"
PLATFORM_IMAGE = f"docker.io/swerebenchv2/jlongster-prettier@{LOCAL_IMAGE}"
ENVIRONMENT_SHA = "9b98a0b3d8b59ff0e442579cbd596d69a4f116adb072ec386d983ff2c8564c61"
SOURCE = "native-001/arm-00084"
QUALIFICATION_ROOT = "preflight/runtime-qualification-026"
QUALIFICATION = f"{QUALIFICATION_ROOT}/{INSTANCE}"
CAMPAIGN_REQUEST = "campaign-020/request.json"
CAMPAIGN_TERMINAL = "campaign-020/closed.json"
CAMPAIGN_WAIT = "campaign-020-os-wait.json"
AUTHORITY = "campaign-020/task-00081/authorization.json"
AUTHORITY_SHA = "f0136a71dfb87d42c379aaa4223ea5318c0b84ea4d1f60f9f704050b805a37e3"
REQUEST = f"{SOURCE}/request.json"
RESULT = f"{SOURCE}/result.json"
IMPLEMENTATION = f"{SOURCE}/implementation.json"
APPLICABILITY = f"{SOURCE}/applicability.json"
AUDIT = "preflight/campaign-020-stopped-audit-001/closed.json"
AUDIT_SHA = "c4ff7fc3cec8d7fc0c2b40757d203e896dfe349349efeda1ff6d37a5a09e19fc"
EVIDENCE = {
    "campaign-020-os-wait.json": "3060e239c369300867582c63f311b18031dead1fd926d5cd62b4385b223c293e",
    "campaign-020/closed.json": "d27dec05f580e759feeb6cce85e2db2a6e9f2f849048287e518abd728b7f0965",
    "campaign-020/request.json": "3e8a308da413cbd346aa8e84417af9b5c327f18af66a755b3fc5ab36cb94f995",
    "campaign-020/task-00081/authorization.json": "f0136a71dfb87d42c379aaa4223ea5318c0b84ea4d1f60f9f704050b805a37e3",
    "native-001/arm-00084/applicability.json": "37d33ad3ac0a39c879beb0112c8262f7872f43be7ae547395e4933a537c8e899",
    "native-001/arm-00084/checkout-request.json": "b312ca94996fbe6d06d59d70eb806a429b3fd6247741b3f79d1ab32eddfb609a",
    "native-001/arm-00084/checkout.json": "4a70c6735b3e77fc31bdaefdfb0af5768d1e32719402c28bae859649aafb989a",
    "native-001/arm-00084/implementation.json": "23f78ae04c89b0364481efbb4395087d1e4ff7178f5c10cd5cedd5b7f09d24e2",
    "native-001/arm-00084/request.json": "f2c773d2affd0adaca1f93fee89cec8ca607b99a445df3e853f31517214b1ac0",
    "native-001/arm-00084/result.json": "d269d8d00a97e70ad9d43d35b0924fd439b92facd2c431bab22753ef605d80c9",
    "native-001/authorization-f0136a71dfb87d42c379aaa4223ea5318c0b84ea4d1f60f9f704050b805a37e3.json": "f0136a71dfb87d42c379aaa4223ea5318c0b84ea4d1f60f9f704050b805a37e3",
    "native-001/vibe-source-00026-unavailable.json": "c6116fc0ffa32e52cbfc9a148368712780dcc6392964c647c1d7ce000a498239",
    "native-001/vibe-source-00030-unavailable.json": "f1f93e9524e6210284ffaabdf739016eab3f1bf118f52d86391fbcde354e2378",
    "native-001/vibe-source-00038-unavailable.json": "4850342c3d1c34f89e9d89f362a26f50c303ce4c00db418b5dac91b6fd1d988d",
    "native-001/vibe-source-00044-unavailable.json": "a7d9803d18d12c38fd25491087072fff9fec9c4d3b70dd5a6a03f321db17790a",
    "native-001/vibe-source-00051-unavailable.json": "e811bb1f8bff010508e933325489a06f40295da87b06c2a3a53fd60f026a3ed3",
    "native-001/vibe-source-00062-unavailable.json": "cd9ce70f805f2d3bbeb2b79a88979fb27f50cbdae7e953c0beb02c6811240c5e",
    "native-001/vibe-source-00078-protected-unknown.json": "141d37f8493ed676c28423f6614c79e0671f6e53e814473a99c90df5e01eadbc",
    "native-001/vibe-source-00080-protected-unknown.json": "be764f7b7bdbd69f4b635cfa2dbf308093a1990a585e0facbb3da16f8de15149",
    "preflight/runtime-qualification-026/jlongster__prettier-249/base/container-cleanup.json": "109a8518420c42a4d4c041298d7f7f3baed3ed1fb58832e99d58f284dc0c7fb5",
    "preflight/runtime-qualification-026/jlongster__prettier-249/base/container-request.json": "8a3b0be6abec40ac3eefc0adf611ed6761b557205a60f8f44e7dcf0fb8e1f95c",
    "preflight/runtime-qualification-026/jlongster__prettier-249/base/receipt.json": "534fb95756b640581aa68b32e185179f3b9c97bb63ab0919ec426097910e18e4",
    "preflight/runtime-qualification-026/jlongster__prettier-249/checkout-request.json": "1f0f517e7cd2c02b7196b383815d2a797dde465cc009d24a4cf255b0c10cbf0e",
    "preflight/runtime-qualification-026/jlongster__prettier-249/checkout.json": "9e31d6ac001918a7f90a3d320f21ae2185964d8c46ffc1966d28e73cb95c8eaa",
    "preflight/runtime-qualification-026/jlongster__prettier-249/qualification.json": "7975bc3021fbac478da480788ceb319e0aed2ea827dab2c780bf31e47e9e1050",
    "preflight/runtime-qualification-026/jlongster__prettier-249/reference/container-cleanup.json": "24ccee857dc1f510fa4f1bc5ef5e4f07f6e6f360b8f259ff09a8213d5f8825ab",
    "preflight/runtime-qualification-026/jlongster__prettier-249/reference/container-request.json": "2248bd8c006ed3f60f2b5f0fadd628c51bf634beef521dd24910c3bd9fcc5d81",
    "preflight/runtime-qualification-026/jlongster__prettier-249/reference/receipt.json": "2e9ef0a0b1739dad665029c24ab6c9bb8cec24dc6bf012e559347342b0a8164f",
}
HASH = re.compile(r"[0-9a-f]{64}\Z")
OWNED = re.compile(r"aml-vibe-[0-9a-f]{32}\Z")
EMPTY = sha256(b"").hexdigest()
ABSENT = {"status": "absent", "present_names": [], "exit_code": 0}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(path, pin):
    _require(path.is_file() and path.resolve() == path and path.stat().st_size <= 1024 * 1024,
             "ordinary bounded Vibe source #81 evidence required")
    raw = path.read_bytes()
    _require(HASH.fullmatch(pin) and sha256(raw).hexdigest() == pin,
             "Vibe source #81 evidence commitment differs")
    doc = parse_json(raw)
    _require(type(doc) is dict, "Vibe source #81 evidence is not an object")
    return doc


def _verify_campaign(items, ledger):
    request, stop, wait, authority = (items[path] for path in (CAMPAIGN_REQUEST, CAMPAIGN_TERMINAL, CAMPAIGN_WAIT, AUTHORITY))
    _require(request["schema"] == stop["schema"] == "personal-memory/external-history-campaign/v1"
             and request["benchmark"] == stop["benchmark"] == "vibemembench"
             and request["manifest_sha256"] == stop["manifest_sha256"] == authority["manifest_sha256"] == MANIFEST_SHA
             and request["ledger"] == authority["ledger"] == str(ledger)
             and request["qualification_directory"] == authority["qualification_directory"] == str(ledger.parent / QUALIFICATION_ROOT)
             and request["previously_closed_arms"] == stop["prev_closed_arms"] == 77
             and request["previously_accounted_schedule_arms"] == stop["prev_accounted_schedule_arms"] == SLOT_INDEX
             and stop["closed_arms"] == 78 and stop["accounted_schedule_arms"] == SLOT_INDEX + 1
             and stop["instance_id"] == INSTANCE and stop["position"] == POSITION
             and stop["pending_arm"] is None and stop["phase"] == "dispatch" and stop["status"] == STOP
             and request["pid"] == wait["pid"] == 12755
             and wait["schema"] == "personal-memory/campaign-os-wait/v1"
             and wait["request_pid_matches_waited_child"] is True and wait["observed_wait_returncode"] == 1
             and wait["request_sha256"] == EVIDENCE[CAMPAIGN_REQUEST] and wait["closed_sha256"] == EVIDENCE[CAMPAIGN_TERMINAL]
             and authority == items[f"native-001/authorization-{AUTHORITY_SHA}.json"]
             and authority["schema"] == "personal-memory/external-history-dispatch-authorization/v1"
             and authority["formal_dispatch_authorized"] is True and authority["provider"] == "codex"
             and authority["arm_ids"] == [ARM_ID], "Vibe source #81 real stopped campaign or wait differs")


def _verify_native(items, root):
    request, result, authority = (items[path] for path in (REQUEST, RESULT, AUTHORITY))
    env = request["environment"]
    qpath = f"{QUALIFICATION}/qualification.json"
    qualified = items[qpath]
    _require(request["arm_id"] == result["arm_id"] == ARM_ID
             and request["authorization_sha256"] == AUTHORITY_SHA and request["manifest_sha256"] == MANIFEST_SHA
             and result["request_sha256"] == digest(request)
             and digest(env) == request["environment_sha256"] == ENVIRONMENT_SHA
             and authority["environment_sha256_by_instance"] == {INSTANCE: ENVIRONMENT_SHA}
             and env["instance_id"] == qualified["instance_id"] == INSTANCE
             and env["base_commit"] == qualified["binding"]["base_commit"] == BASE
             and env["image_id"] == qualified["image_id"] == LOCAL_IMAGE
             and env["evaluator_spec_sha256"] == qualified["binding"]["evaluator_spec_sha256"]
             and env["controls_receipt_sha256"] == EVIDENCE[qpath]
             and env["base_target"] is qualified["base_target"] is False
             and env["reference_target"] is qualified["reference_target"] is qualified["reference_regression"] is True
             and env["isolated_controls"] is env["owned_controls_absent"] is qualified["verified"] is True
             and qualified["owned_absence"] == ABSENT and qualified["provider_called"] is False
             and len(request["offered_cards"]) == 4
             and all(card["repository"] == "jlongster/prettier" for card in request["offered_cards"])
             and result["stop"] == STOP and "solver_status" not in result
             and all(result[key] is None for key in ("formal", "candidate_tree_sha256", "selected_card",
                 "written_card", "capture_unchanged", "admission", "cross_repository_code_evidence_sha256"))
             and result["received_cards"] == {"implementation": []}
             and set(result["roles"]) == {"applicability", "implementation"}
             and not any((root / SOURCE / name).exists() or (root / SOURCE / name).is_symlink()
                         for name in ("review.json", "capture.json", "memory-card.json", "evaluation", "fault.json")),
             "Vibe source #81 no longer matches its exact attempted unscored source")
    for role, path in (("applicability", APPLICABILITY), ("implementation", IMPLEMENTATION)):
        terminal = items[path]
        _require(terminal == result["roles"][role] and terminal["role"] == role and terminal["provider"] == "codex"
                 and terminal["stdin_submitted"] is terminal["owned_process_group_absent"] is True
                 and terminal["credit_observation"] == "not_observed" and terminal["credit_terminal_error_count"] == 0,
                 "Vibe source #81 role was not exactly submitted, reaped, and free of classified credit")
    applicability, impl = items[APPLICABILITY], items[IMPLEMENTATION]
    _require(applicability["completed"] is True and applicability["stop_cause"] is None
             and applicability["provider_error_envelope_count"] == applicability["exit_code"] == 0
             and impl["completed"] is False and impl["exit_code"] == -9
             and impl["stop"] == impl["stop_cause"] == impl["original_stop_cause"] == impl["local_stop"] == STOP
             and impl["provider_error_envelope_count"] == impl["events"]["error"] == 1
             and impl["events"]["turn.completed"] == 0 and impl["memory_sha256"] == EMPTY,
             "Vibe source #81 implementation deadline/error observation differs from its protected stop")
    return qualified


def _resources(items, qualified):
    resources = []
    for scope, path, cleanup in (
        ("controls_checkout", f"{QUALIFICATION}/checkout-request.json", f"{QUALIFICATION}/checkout.json"),
        ("controls_base", f"{QUALIFICATION}/base/container-request.json", f"{QUALIFICATION}/base/container-cleanup.json"),
        ("controls_reference", f"{QUALIFICATION}/reference/container-request.json", f"{QUALIFICATION}/reference/container-cleanup.json"),
        ("candidate_checkout", f"{SOURCE}/checkout-request.json", f"{SOURCE}/checkout.json"),
    ):
        request, terminal = items[path], items[cleanup]
        name, token = request["name"], request["token"]
        _require(OWNED.fullmatch(name) and name == terminal["name"] and terminal["absent"] is True
                 and request["instance_id"] == INSTANCE and request["base_commit"] == BASE
                 and request["network"] == "none" and re.fullmatch(r"[0-9a-f]{32}", token)
                 and request["platform_image"] == PLATFORM_IMAGE, "Vibe source #81 resource is outside exact scope")
        empty = {"exit_code": 0, "matched_count": 0}
        resources.append({"scope": scope, "name": name, "owner_token": token,
                          "exact_name": empty, "exact_owner_label": empty})
    _require(len({r["name"] for r in resources}) == len({r["owner_token"] for r in resources}) == 4
             and qualified["names"] == [r["name"] for r in resources[:3]],
             "Vibe source #81 exact four owned resources are not bound")
    return resources


def _verify_audit(items, resources):
    audit = items[AUDIT]
    typed = audit["current_arm"]
    expected_prior = [{"position": pos, "receipt_sha256": EVIDENCE[f"native-001/vibe-source-{pos:05d}-protected-unknown.json"]}
                      for pos in (78, 80)]
    _require(audit["schema"] == "personal-memory/external-history-stopped-audit/v1"
             and audit["campaign_terminal_metadata"] == items[CAMPAIGN_TERMINAL]
             and audit["controller_os_wait"] == items[CAMPAIGN_WAIT]
             and audit["controller_pid_absent"] is True and audit["controller_ps_exit_code"] == 1
             and audit["shared_credit_stop_receipt_exists"] is audit["frontier_native_request_exists"]
             is audit["frontier_authorization_exists"] is False
             and audit["first_untouched_position"] == POSITION + 1 and audit["first_untouched_arm_slot"] == SLOT_INDEX + 2
             and audit["audit_container_creations"] == audit["audit_provider_calls"] == 0
             and audit["source_pins_unchanged"] is True
             and audit["prior_attempted_unknown_preservation"] == expected_prior
             and audit["prior_unstarted_hold_records_unchanged_count"] == 6
             and audit["independent_docker_query"] == {
                 "status": "absent", "registered_count": 4, "exact_query_count": 8, "resources": resources,
             }
             and all(audit["evidence_sha256"].get(path) == pin for path,pin in EVIDENCE.items()),
             "Vibe source #81 independent wait, preserved prefix or scoped ownership audit differs")
    _require(typed["T"] is typed["R"] is None and typed["instance_id"] == INSTANCE
             and typed["position"] == POSITION and typed["slot"] == SLOT_INDEX + 1 and typed["stop"] == STOP
             and typed["applicability_and_implementation_process_groups_recorded_absent"]
             is typed["implementation_stdin_submitted"] is typed["implementation_packet_digest_recomputed"] is True
             and typed["implementation_completed"] is typed["review_started"] is typed["formal_evaluation_started"]
             is typed["capture_started"] is typed["wrote_card"] is typed["satisfies_clean_deadline_predicate"] is False
             and typed["implementation_exit_code"] == -9
             and typed["selected_card_count"] == typed["implementation_delivered_cards"]
             == typed["implementation_credit_terminal_error_count"] == 0
             and typed["implementation_provider_error_envelope_count"] == 1
             and typed["credit_observation"] == "not_observed" and typed["offered_earlier_cards"] == 4
             and typed["offered_source_slots"] == [73, 77, 78, 82],
             "Vibe source #81 typed deadline, delivery, or no-credit assessment differs")


def verified_record(manifest, manifest_sha, ledger):
    """Read only exact pinned administrative metadata. This never calls the evaluator."""
    ledger = Path(ledger).absolute()
    root = ledger.parent
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "vibemembench"
             and ledger.name == "native-001" and root.name == "vibemembench-online-20261124-001"
             and ledger.resolve() == ledger, "protected deadline requires the exact Vibe ledger")
    slots = [(row, arm) for row in manifest["rows"] for arm in row["arms"]]
    row, arm = slots[SLOT_INDEX]
    _require(row["position"] == POSITION and row["instance_id"] == INSTANCE and row["phase"] == "history_source"
             and arm["arm_id"] == ARM_ID and arm["condition"] == "ACQUIRE_FRESH_HISTORY"
             and row["base_commit"] == BASE and row["repository"] == "jlongster/prettier"
             and slots[SLOT_INDEX + 1][0]["position"] == POSITION + 1,
             "protected deadline is outside the exact case and schedule slot")
    pins = {**EVIDENCE, AUDIT: AUDIT_SHA}
    items = {path: _read(root / path, pin) for path,pin in pins.items()}
    _verify_campaign(items, ledger)
    qualified = _verify_native(items, root)
    _verify_audit(items, _resources(items, qualified))
    return {
        "schema": "personal-memory/vibe-protected-attempt-continuation/v1",
        "manifest_sha256": MANIFEST_SHA, "instance_id": INSTANCE, "arm_id": ARM_ID,
        "position": POSITION, "slot": SLOT_INDEX + 1, "original_stop": STOP,
        "target": None, "regression": None, "written_card": None,
        "implementation_submitted": True, "review_started": False, "formal_evaluation_started": False,
        "implementation_provider_error_envelopes": 1, "provider_error_cause": "unverified",
        "credit_observation": "not_observed", "clean_budget_unknown": False,
        "rerun_authorized": False, "score_change_authorized": False,
        "scope": "permit_future_unstarted_arms_under_new_normal_authorization",
        "typed_assessment": "implementation_deadline_with_provider_error_envelope_no_formal_attempt",
        "evidence_sha256": pins,
    }
