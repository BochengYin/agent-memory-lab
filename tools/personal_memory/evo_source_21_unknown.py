"""Administrative continuation for the already attempted Evo source row 21."""

from hashlib import sha256
from pathlib import Path
import re

from tools.memory_rule_search.loop import digest, parse_json


POSITION = 21
SLOT_INDEX = 28
INSTANCE = "django__django-10999"
ARM_ID = f"evoagentbench/{INSTANCE}/seed"
STOP = "unverified_target_score"
FINISHED = "all_arms_attempted_with_protected_unknown"
RECORD_NAME = "evo-source-00021-protected-unknown.json"
MANIFEST_SHA = "a3f685d8aaa065007cf2f886f79b9b81a533e2cb0810cc9a9d009c2283a5460a"
SOURCE = "native-001/arm-00029"
PRIOR = "native-001/arm-00028"
AUDIT = "session-window-012-unverified-target-independent-closure.json"
START = "session-window-012-start.json"
TERMINAL = "session-window-012.json"
WAIT = "session-window-012-os-wait.json"
AUTHORITY = "authorization-window-012.json"
AUTHORITY_SHA = "7286c1d8b007d3eadbecd1aaa7c2b678225e700d734c9fce8a7d85bfc1e0f6c7"
RESULT = f"{SOURCE}/result.json"
REQUEST = f"{SOURCE}/request.json"
FORMAL = f"{SOURCE}/evaluation/receipt.json"
EVIDENCE = {
    AUDIT: "ce78c26bb9a39500c1eb4c529174721d690e1c2439eeb458b285955a67bf4c54",
    START: "e25bde2b6aa723cfebb64cd0d972118a632fe24da5831d1a98de02d50ee3bdbb",
    TERMINAL: "8dc37a12bcd69dac6f00af28220ef27a470fb2c4e378cf295bf638668d19fd69",
    WAIT: "9259f6e46c6265fa92c4bb553cffd9b80a5c013d3ba209cc9a90c6f56a43e38b",
    AUTHORITY: AUTHORITY_SHA,
    f"native-001/authorization-{AUTHORITY_SHA}.json": AUTHORITY_SHA,
    REQUEST: "6258ea7eb242dba906dd8f33c9e4059849935c772f82988a03fe95b47870da0e",
    RESULT: "c25fa73b57d667f8544738c57268c5036f4fe1587f4dd4c05e56a62a7f083152",
    FORMAL: "77ed9b19f67b4cdbfb59f2649c0cbae2936fc7b03ae045770c89d57abb3f9db4",
    f"{PRIOR}/result.json": "641b1084521ed144069ace6ee76fabc6533440e3d0728eab8c891f58d95f22ae",
}
HASH = re.compile(r"[0-9a-f]{64}\Z")
OWNED = re.compile(r"aml-evo-[0-9a-f]{32}\Z")
EMPTY = sha256(b"").hexdigest()


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(path, pin):
    _require(path.is_file() and path.resolve() == path and path.stat().st_size <= 1024 * 1024,
             "ordinary bounded Evo source #21 evidence required")
    raw = path.read_bytes()
    _require(HASH.fullmatch(pin) and sha256(raw).hexdigest() == pin,
             "Evo source #21 evidence commitment differs")
    result = parse_json(raw)
    _require(type(result) is dict, "Evo source #21 evidence is not an object")
    return result


def verified_record(manifest, manifest_sha, ledger):
    """Read exact terminal metadata only, without scoring, cleanup or role invocation."""
    ledger = Path(ledger).absolute()
    root = ledger.parent
    _require(manifest_sha == MANIFEST_SHA and manifest["benchmark"] == "evoagentbench"
             and ledger.name == "native-001" and root.name == "evoagentbench-online-20261124-001"
             and ledger.resolve() == ledger, "protected UNKNOWN requires the exact Evo ledger")
    slots = [(row, arm) for row in manifest["rows"] for arm in row["arms"]]
    row, arm = slots[SLOT_INDEX]
    prior_row, prior_arm = slots[SLOT_INDEX - 1]
    _require(row["position"] == POSITION and row["instance_id"] == INSTANCE and row["phase"] == "history_source"
             and arm["arm_id"] == ARM_ID and arm["condition"] == "ACQUIRE_FRESH_HISTORY"
             and row["repository"] == "django/django"
             and row["base_commit"] == "36300ef336e3f130a0dadc1143163ff3d23dc843"
             and prior_row["position"] == POSITION - 1 and slots[SLOT_INDEX + 1][0]["position"] == POSITION + 1,
             "protected UNKNOWN is outside the exact source and schedule slot")

    items = {relative: _read(root / relative, pin) for relative, pin in EVIDENCE.items()}
    audit, start, terminal, wait, auth, request, result, formal, previous = (
        items[path] for path in (AUDIT, START, TERMINAL, WAIT, AUTHORITY, REQUEST, RESULT, FORMAL, f"{PRIOR}/result.json")
    )
    _require(auth == items[f"native-001/authorization-{AUTHORITY_SHA}.json"]
             and auth["schema"] == "personal-memory/external-history-dispatch-authorization/v1"
             and auth["manifest_sha256"] == terminal["manifest_sha256"] == MANIFEST_SHA
             and auth["ledger"] == terminal["ledger"] == str(ledger)
             and auth["formal_dispatch_authorized"] is True and auth["provider"] == "codex"
             and auth["arm_ids"] == [prior_arm["arm_id"], ARM_ID]
             and start["schema"] == "personal-memory/window-os-start/v1"
             and terminal["schema"] == "personal-memory/external-history-session/v1"
             and wait["schema"] == "personal-memory/window-os-wait/v1"
             and start["pid"] == wait["pid"] == terminal["pid"] == 94123
             and start["authorization_sha256"] == terminal["authorization_sha256"]
             == wait["authorization_sha256"] == AUTHORITY_SHA
             and wait["observed_wait_returncode"] == 1 and wait["terminal_pid_matches_waited_child"] is True
             and wait["terminal_sha256"] == EVIDENCE[TERMINAL]
             and terminal["status"] == STOP and terminal["benchmark"] == "evoagentbench"
             and terminal["previously_closed_arms"] == 27
             and terminal["closed_arms"] == terminal["accounted_schedule_arms"] == SLOT_INDEX + 1
             and terminal["pending_arm"] is None, "Evo source #21 lacks genuine stopped controller closure")

    names = audit["docker_exact_names"]
    absence = audit["independent_docker_query"]
    _require(audit["schema"] == "personal-memory/evo-window-independent-closure/v1"
             and audit["closure_status"] == "verified_unverified_target_stop"
             and audit["window_verified"] is audit["full_execution_verified"] is False
             and audit["actual_controller_wait"] == wait and audit["controller_pid_absent"] is True
             and audit["terminal_status"] == STOP and audit["ever_closed_arms"] == SLOT_INDEX + 1
             and audit["authorized_window_positions"] == audit["window_positions"] == [20, 21]
             and len(names) == len(set(names)) == 10 and all(OWNED.fullmatch(name) for name in names)
             and absence == {"status": "absent", "present_names": [], "exit_code": 0}
             and all(audit["evidence_sha256"][str(root / path)] == EVIDENCE[path]
                     for path in (START, TERMINAL, WAIT, AUTHORITY, REQUEST, RESULT, FORMAL, f"{PRIOR}/result.json")),
             "Evo source #21 lacks independent exact-owned absence")
    prior_audit, source_audit = audit["actual_results"]
    _require(previous["arm_id"] == prior_audit["arm_id"] == prior_arm["arm_id"]
             and previous["stop"] is prior_audit["stop"] is None and prior_audit["slot"] == SLOT_INDEX
             and source_audit["arm_id"] == ARM_ID and source_audit["slot"] == SLOT_INDEX + 1
             and source_audit["position"] == POSITION and source_audit["stop"] == STOP
             and source_audit["T"] is source_audit["wrote_card"] is None and source_audit["R"] is True,
             "Evo source #21 independent results differ")

    environment = request["environment"]
    evaluation = result["formal"]
    _require(request["arm_id"] == result["arm_id"] == ARM_ID
             and request["authorization_sha256"] == AUTHORITY_SHA and request["manifest_sha256"] == MANIFEST_SHA
             and result["request_sha256"] == digest(request)
             and request["environment_sha256"] == auth["environment_sha256_by_instance"][INSTANCE] == digest(environment)
             and environment["instance_id"] == INSTANCE and environment["base_commit"] == row["base_commit"]
             and result["stop"] == STOP and result["written_card"] is result["admission"] is result["capture_unchanged"] is None
             and result["selected_card"] is None and result["received_cards"] == {"implementation": [], "review": []}
             and evaluation["receipt_sha256"] == EVIDENCE[FORMAL]
             and formal["instance_id"] == evaluation["instance_id"] == INSTANCE
             and formal["candidate_tree_sha256"] == evaluation["candidate_tree_sha256"] == result["candidate_tree_sha256"]
             and formal["base_commit"] == row["base_commit"]
             and formal["evaluator_spec_sha256"] == evaluation["evaluator_spec_sha256"] == environment["evaluator_spec_sha256"]
             and formal["image_id"] == evaluation["image_id"] == environment["image_id"]
             and formal["target"] is evaluation["target"] is None and formal["regression"] is evaluation["regression"] is True
             and formal["mode"] == evaluation["mode"] == "candidate"
             and formal["owned_absence_verified"] is evaluation["owned_absence"] is True
             and formal["provider_called"] is evaluation["provider_called"] is False
             and formal["target_counts"] == {"declared": 2, "failed": 0, "passed": 0, "unknown": 2}
             and formal["regression_counts"] == {"declared": 10, "failed": 0, "passed": 10, "unknown": 0}
             and formal["official_parser_completed"] is True and formal["official_resolved"] is False
             and not any((root / SOURCE / name).exists() or (root / SOURCE / name).is_symlink()
                         for name in ("memory-card.json", "capture.json", "fault.json")),
             "Evo source #21 protected T/R, admission or input identity differs")
    role_pins = {}
    for relative, outcome, roles in (
        (PRIOR, previous, {"applicability", "implementation", "review", "capture"}),
        (SOURCE, result, {"applicability", "implementation", "review"}),
    ):
        _require(set(outcome["roles"]) == roles, "Evo E012 native role evidence differs")
        for role in sorted(roles):
            path = root / relative / f"{role}.json"
            pin = audit["evidence_sha256"][str(path)]
            role_pins[f"{relative}/{role}.json"] = pin
            receipt = _read(path, pin)
            _require(receipt == outcome["roles"][role] and receipt["role"] == role and receipt["provider"] == "codex"
                     and receipt["completed"] is receipt["owned_process_group_absent"] is receipt["stdin_submitted"] is True
                     and receipt["stop_cause"] is None and receipt["credit_observation"] == "not_observed"
                     and receipt["credit_terminal_error_count"] == receipt["provider_error_envelope_count"] == receipt["exit_code"] == 0
                     and (relative != SOURCE or role == "applicability" or receipt["memory_sha256"] == EMPTY),
                     "Evo E012 role credit, exit or cleanup evidence differs")
    return {
        "schema": "personal-memory/evo-protected-attempt-continuation/v1",
        "manifest_sha256": MANIFEST_SHA, "instance_id": INSTANCE, "arm_id": ARM_ID,
        "position": POSITION, "slot": SLOT_INDEX + 1, "original_stop": STOP,
        "target": None, "regression": True, "written_card": None,
        "rerun_authorized": False, "score_change_authorized": False,
        "scope": "permit_future_unstarted_arms_under_new_normal_authorization",
        "evidence_sha256": {**EVIDENCE, **role_pins},
    }
