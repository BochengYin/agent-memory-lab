"""Pure metadata coverage for protected165 plus untouched35 and environment epochs."""
from __future__ import annotations
from collections import Counter
import hashlib
import json
import re
SCHEMA="rsi-memory-v1.multiepoch-descriptive-report/v1"
VERIFIED="MULTI_EPOCH_DESCRIPTIVE_COVERAGE_VERIFIED"
INCOMPLETE="MULTI_EPOCH_DESCRIPTIVE_INCOMPLETE"
ASSIGNMENT_FIELDS=("provider","repo_id","original_job_id","cell_id","scenario_id","task_id","position","arm","role","repetition","family","dataset")
STATES=("PASS","FAIL","UNKNOWN")
MPL_ORIGINAL = "MPL_ORIGINAL_FORMAL_ONLY_V1"
MPL_ISOLATED = "MPL_DIAGNOSTIC_ISOLATION_V2"
UNCHANGED = "UNCHANGED_ARTIFACT_POLICY"
PAIR_LABELS={("PASS","FAIL"):"memory_pass_none_fail",("FAIL","PASS"):"memory_fail_none_pass",("PASS","UNKNOWN"):"memory_pass_none_unknown",("UNKNOWN","PASS"):"memory_unknown_none_pass",("PASS","PASS"):"both_pass",("FAIL","FAIL"):"both_fail",("UNKNOWN","UNKNOWN"):"both_unknown",("FAIL","UNKNOWN"):"memory_fail_none_unknown",("UNKNOWN","FAIL"):"memory_unknown_none_fail"}


class ContractError(ValueError):
    """A contradiction of the approved contract, rather than missing progress."""

def require(condition, message):
    if not condition:
        raise ContractError(message)

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()

def is_hash(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None

def valid_ref(value):
    return (type(value) is dict and set(value) == {"path", "sha256"} and
        type(value.get("path")) is str and bool(value["path"]) and is_hash(value.get("sha256")))

def administrative_unknown(record):
    """Actual certificate verification occurs in the independent IO adapter, never grants a score."""
    return (record.get("administrative_admission") is True and
        valid_ref(record.get("administrative_certificate")) and record.get("started") is True and
        record.get("raw_status") == "infrastructure_failed" and record.get("proof_valid") is False and
        record.get("formal_evidence_valid") is False and record.get("target_pass") is None and
        record.get("regression_pass") is None and record.get("cleanup_proven") is True and
        not record.get("memory_written") and not record.get("memory_admitted") and not record.get("produced_cards"))

def key(assignment):
    require(isinstance(assignment, dict), "typed assignment required")
    require(all(name in assignment for name in ASSIGNMENT_FIELDS), "assignment identity missing")
    require(assignment["provider"] in ("codex", "claude"), "foreign provider")
    require(assignment["arm"] in ("none", "memory"), "foreign arm")
    require(type(assignment["position"]) is int and assignment["position"] > 0,
        "original global position required")
    require(assignment["role"] == ("source" if assignment["arm"] == "memory" else "target"),
        "arm/role differs")
    require(assignment["repetition"] == 1 and assignment["dataset"] == "development",
        "new repetition or dataset forbidden")
    return "/".join(assignment[name] for name in ("provider", "repo_id", "cell_id"))

def assignment_identity(assignment):
    return {name: assignment[name] for name in ASSIGNMENT_FIELDS}

def historical_identity(record):
    """Archived certificates carry public9 assignment plus provider/repo context."""
    assignment = record.get("assignment")
    require(type(assignment) is dict, "historical public assignment required")
    provider = record.get("provider", assignment.get("provider"))
    repo = record.get("repo_id", assignment.get("repo_id"))
    require(provider in ("codex", "claude") and type(repo) is str and bool(repo),
        "historical provider/repository context missing")
    for name, expected in (("provider", provider), ("repo_id", repo)):
        require(name not in assignment or assignment[name] == expected,
            "historical assignment contradicts its provider/repository context")
    public_fields = tuple(n for n in ASSIGNMENT_FIELDS if n not in ("provider", "repo_id", "original_job_id"))
    require(all(n in assignment for n in public_fields), "historical public assignment identity missing")
    return "/".join((provider, repo, assignment["cell_id"]))

def index_records(records, expected, epoch):
    require(type(records) is list, "typed audit records required")
    result = {}
    for record in records:
        identity = key(record.get("assignment"))
        require(identity not in result and identity in expected, "duplicate or unregistered record")
        require(assignment_identity(record["assignment"]) == assignment_identity(expected[identity]),
            "original assignment changed")
        expected_epoch = epoch[identity] if type(epoch) is dict else epoch
        require(record.get("source_epoch") == expected_epoch, "record labelled with wrong source epoch")
        require(type(record.get("started")) is bool, "typed started flag required")
        require(type(record.get("proof_valid")) is bool and
            type(record.get("formal_evidence_valid")) is bool, "typed audit flags required")
        for field in ("target_pass", "regression_pass"):
            require(record.get(field) is None or type(record[field]) is bool, "typed nullable verdict required")
        if record["formal_evidence_valid"]:
            require(record["proof_valid"] and record["started"] and
                type(record["target_pass"]) is type(record["regression_pass"]) is bool,
                "formal result lacks actual audited boolean verdicts")
        if record.get("administrative_admission") is not None:
            require(type(record["administrative_admission"]) is bool, "typed administrative admission required")
            if record["administrative_admission"]:
                require(valid_ref(record.get("administrative_certificate")) and record["started"] and
                    record["formal_evidence_valid"] is False and record["target_pass"] is record["regression_pass"] is None and
                    record.get("cleanup_proven") is True and not record.get("memory_written") and
                    not record.get("memory_admitted") and not record.get("produced_cards"),
                    "administrative admission cannot grant a formal result/card or bypass cleanup")
        require(not record.get("memory_admitted") or record.get("memory_written") is True,
            "admitted memory was not written")
        result[identity] = record
    return result

def observed(record):
    return bool(record and record.get("proof_valid") is True and
        record.get("formal_evidence_valid") is True)

def label(value):
    require(value is None or type(value) is bool, "typed verdict required")
    return "UNKNOWN" if value is None else "PASS" if value else "FAIL"

def card_index(records):
    cards = {}
    for identity, record in records.items():
        produced = record.get("produced_cards", [])
        require(type(produced) is list, "typed produced-card metadata required")
        if record.get("memory_admitted"):
            require(record["assignment"]["arm"] == "memory" and observed(record) and
                record["target_pass"] is record["regression_pass"] is True and
                record.get("capture_proven") is True and
                record.get("capture_cleanup_proven") is True and
                record.get("cleanup_proven") is True and len(produced) == 1,
                "memory admission requires actual dualPASS/capture/cleanup")
        else:
            require(not produced, "unadmitted cell supplied a card")
        for card in produced:
            card_id = card.get("card_id")
            require(isinstance(card_id, str) and card_id and card_id not in cards,
                "duplicate or missing card identity")
            require(card.get("source_assignment_key") == identity and
                card.get("source_epoch") == record["source_epoch"] and
                is_hash(card.get("content_sha256")) and is_hash(card.get("body_sha256")) and type(card.get("body_bytes")) is int and
                card["body_bytes"] > 0, "card source/hash/bytes differs")
            cards[card_id] = {**card, "source": record["assignment"]}
    return cards

def verify_lineage(records, cards, checkpoint_ids, original_keys):
    state = {}
    for identity, record in records.items():
        assignment = record["assignment"]
        bank = record.get("bank_before_card_ids", [])
        selected = record.get("selected_card_ids", [])
        deliveries = record.get("deliveries", [])
        require(type(bank) is type(selected) is type(deliveries) is list,
            "typed bank/selection/delivery metadata required")
        require(len(bank) == len(set(bank)) and len(selected) == len(set(selected)) <= 2,
            "duplicate card or retrieval limit violation")
        if assignment["arm"] == "none":
            require(not bank and not selected and not record.get("memory_written") and
                not record.get("memory_admitted"), "NONE memory leak")
        elif record.get("started"):
            require(bank == state.get((assignment["provider"], assignment["repo_id"]), []),
                "MEMORY bank is not the exact earlier admitted arm history")
        for card_id in bank:
            require(card_id in cards, "bank references a missing card")
            source = cards[card_id]["source"]
            require(source["provider"] == assignment["provider"] and
                source["repo_id"] == assignment["repo_id"] and
                source["scenario_id"] == assignment["scenario_id"] and
                source["arm"] == "memory" and source["position"] < assignment["position"],
                "foreign or same/future-position memory")
            if cards[card_id]["source_assignment_key"] in original_keys and identity not in original_keys:
                require(card_id in checkpoint_ids, "old history bypassed the approved checkpoint")
        require(set(selected) <= set(bank), "selected card absent from bank")
        by_role = {}
        for delivery in deliveries:
            role = delivery.get("role")
            require(role in ("implementation", "review") and role not in by_role,
                "duplicate or foreign native role")
            require(delivery.get("selected_card_ids") == selected,
                "actual role packet differs from selected cards")
            if delivery.get("delivery_proven"):
                require(is_hash(delivery.get("packet_sha256")) and
                    type(delivery.get("packet_bytes")) is int and 0 < delivery["packet_bytes"] <= 6000 and
                    delivery.get("packet_bound_to_actual_input") is True and
                    is_hash(delivery.get("recorded_input_sha256")) and
                    delivery["recorded_input_sha256"] == delivery.get("actual_native_input_sha256") and
                    type(delivery.get("recorded_input_bytes")) is int and
                    delivery["recorded_input_bytes"] == delivery.get("actual_native_input_bytes"),
                    "actual native input delivery not proven")
            by_role[role] = delivery
        if record.get("two_role_delivery_proven"):
            require(selected and set(by_role) == {"implementation", "review"} and
                all(d.get("delivery_proven") is True for d in by_role.values()) and
                len({(d["packet_sha256"], d["packet_bytes"]) for d in by_role.values()}) == 1,
                "claimed two-role exposure lacks both actual witnesses")
        # No claim is made when a valid budget stop prevented the second role.
        if record.get("proof_valid") and record.get("started"):
            require(record.get("bank_size_before") == len(bank) and
                record.get("bank_size_after") == len(bank) + int(bool(record.get("memory_admitted"))),
                "bank growth differs from actual admission")
        if record.get("memory_admitted"):
            state.setdefault((assignment["provider"], assignment["repo_id"]), []).append(
                record["produced_cards"][0]["card_id"])


def prior_replay_valid(contract, evidence, records):
    replay = evidence["historical_replay"]
    require(evidence.get("historical_replay_fresh") is True and replay.get("proof_valid") is True and
        replay.get("issues") == [] and replay.get("model_calls") == 0 and
        replay.get("metadata_audit_children") == 6 and
        replay.get("source_epochs") == contract["historical_source_epochs"] and
        replay.get("guard_denied_attempts") == {"unselected_scenario_io": 0, "process_or_socket": 0},
        "old formal observations require real fresh source-separated audit")
    certificates = replay["historical_certificates"]
    require(len(certificates) == 5 and [x["source_epoch_sha256"] for x in certificates] ==
        contract["historical_source_epochs"] and [x["archive_source_count"] for x in certificates] == [340, 342, 343, 344, 346] and
        [len(x["records"]) for x in certificates] == [12, 8, 29, 74, 42] and
        certificates[-1].get("nested_metadata_children") == 1 and
        all(x.get("historical_dependency_reproduction_complete") is False for x in certificates),
        "historical archives must retain340/342/343/344/346 with auxiliary limitation")
    replay_records = replay["records"]
    require(len(replay_records) == len(records) == 165 and
        [historical_identity(x) for x in replay_records] == list(records),
        "historical certificate/normalized assignment order differs")
    for actual, normalized in zip(replay_records, records.values()):
        proof = actual["proof"]
        require(all(actual["assignment"][n] == normalized["assignment"][n]
            for n in ASSIGNMENT_FIELDS if n in actual["assignment"]),
            "historical public assignment changed after replay")
        require(actual["run_id"] == normalized["run_id"] and actual["source_epoch"] == normalized["source_epoch"] and
            (proof.get("formal_evidence_valid") is True and proof.get("proof_valid") is True) == normalized["formal_evidence_valid"],
            "old source replay cannot be replaced by normalized saved flags")
        require(proof.get("proof_valid") is normalized["proof_valid"],
            "historical proof validity changed after source replay")
        if normalized["formal_evidence_valid"] or normalized.get("budget_stop_proven"):
            require(actual.get("saved_non_source_proof_equal") is True and
                proof["target_pass"] is normalized["target_pass"] and
                proof["regression_pass"] is normalized["regression_pass"], "historical verdict changed after source replay")
        if normalized.get("budget_stop_proven"):
            require(proof.get("budget_stop_proven") is True or proof.get("gateway_budget_stop_proven") is True,
                "historical budget UNKNOWN lacks actual replayed budget evidence")
        if normalized.get("administrative_admission"):
            require(actual.get("administrative_admission") is True and
                actual.get("administrative_certificate") == normalized.get("administrative_certificate"),
                "UNKNOWN administrative certificate differs from fresh source replay")
    for certificate in certificates:
        for aux in certificate.get("auxiliary_dependencies", []):
            require(aux.get("historical_sha256") is None and aux.get("metadata_provenance") == "CURRENT_PINNED_ONLY",
                "unknown historical auxiliary version must remain null")


def qualification_valid(result):
    rows = result.get("qualification_records", [])
    if type(rows) is not list or len(rows) != 3:
        return False
    by_kind = {r.get("kind"): r for r in rows}
    return (set(by_kind) == {"memory", "read", "none"} and
        all(r.get("proof_valid") is True and r.get("formal_evidence_valid") is True and
            r.get("target_pass") is r.get("regression_pass") is True and r.get("cleanup_proven") is True for r in rows) and
        by_kind["memory"].get("memory_admitted") is True and by_kind["memory"].get("capture_proven") is True and
        by_kind["read"].get("selected_card_count", 0) > 0 and by_kind["read"].get("two_role_delivery_proven") is True and
        by_kind["none"].get("selected_card_count") == 0)


def jobs_closed(contract, evidence, records):
    expected = contract["new_jobs"]
    require(type(expected) is list and len(expected) == 4 and [j["kind"] for j in expected[:2]] == ["qualification"] * 2 and
        [j["provider"] for j in expected[:2]] == ["codex", "claude"] and
        all(j["kind"] == "primary" for j in expected[2:]) and
        [j["expected_count"] for j in expected] == [3, 3, 15, 20] and
        [j["job_id"] for j in expected[2:]] == ["codex-astropy", "claude-astropy"] and
        len({j["job_id"] for j in expected}) == 4, "freshq6, Codex/Astropy suffix15 and Claude/Astropy20 required")
    require(all(type(j["assignment_keys"]) is list and
        len(j["assignment_keys"]) == len(set(j["assignment_keys"])) == j["expected_count"]
        for j in expected), "job assignment identities/count differ")
    primary = [k for j in expected[2:] for k in j["assignment_keys"]]
    qualification = [k for j in expected[:2] for k in j["assignment_keys"]]
    require(primary == contract["new_primary_keys"] and len(set(primary)) == 35,
        "new job cover is not exact original untouched35")
    universe = {key(a): a for a in contract["original_primary_universe"]}
    require(len(set(qualification)) == 6 and not set(qualification) & set(universe) and
        all(j["job_id"] == j["provider"] + "-qualification" and
            all(k.startswith(j["provider"] + "/qualification/") for k in j["assignment_keys"])
            for j in expected[:2]), "fresh qualification identities overlap primary or differ from provider")
    for job in expected[2:]:
        assignments = [universe[k] for k in job["assignment_keys"]]
        require(all(a["provider"] == job["provider"] and a["original_job_id"] == job["job_id"]
            for a in assignments) and job["job_id"] != "codex-pytest",
            "new main provider/job differs or retries protected Codex pytest")
    rows = evidence.get("job_results", [])
    require(type(rows) is list and len({r["job_id"] for r in rows}) == len(rows), "duplicate actual job record")
    by_id = {r["job_id"]: r for r in rows}
    require(set(by_id) <= {j["job_id"] for j in expected}, "unregistered job record")
    qpass = all(by_id.get(j["job_id"], {}).get("closed_verified") is True and
        by_id[j["job_id"]].get("qualification_gate_passed") is True and qualification_valid(by_id[j["job_id"]]) for j in expected[:2])
    require(not any(r["started"] for r in records.values()) or qpass,
        "primary started before both new fresh qualification proofs")
    complete = qpass and len(rows) == 4
    for job in expected:
        row = by_id.get(job["job_id"])
        if row is None:
            complete = False
            continue
        require(row.get("source_epoch") == contract["new_source_epoch"] and
            row.get("assignment_keys") == job["assignment_keys"], "actual job source or order differs")
        if row.get("closed_verified") is True:
            require(row.get("observed_count") == job["expected_count"] and row.get("source_unchanged") is True and
                row.get("argv_verified") is True and row.get("owned_process_wait_verified") is True and row.get("returncode") == 0,
                "job closure lacks exact current source/argv/OS wait/count")
            if job["kind"] == "primary":
                require(all(k in records and records[k]["started"] for k in job["assignment_keys"]),
                    "closed job lacks its actual primary assignments")
        else:
            complete = False
    execution = evidence.get("execution", {})
    return (complete and execution.get("closed_verified") is True and execution.get("source_unchanged") is True and
        execution.get("new_job_count") == 4 and execution.get("all_owned_children_closed") is True and
        execution.get("automatic_retries") == 0)


def environment_contract(contract, universe):
    """The old three MPL attempts and future37 are different environments."""
    expected = {key(a): (MPL_ORIGINAL if index < 123 else MPL_ISOLATED)
        if a["repo_id"] == "matplotlib" else UNCHANGED for index, a in enumerate(universe)}
    require(contract.get("environment_policy_by_assignment") == expected,
        "environment assignment map differs from old MPL3/new MPL37/unchanged others")
    by_pair = {}
    for assignment in universe:
        by_pair.setdefault((assignment["provider"], assignment["repo_id"],
            assignment["task_id"], assignment["position"]), {})[assignment["arm"]] = assignment
    masks = []
    for (provider, repo, task, position), arms in by_pair.items():
        require(set(arms) == {"memory", "none"}, "paired identity incomplete")
        if expected[key(arms["memory"])] != expected[key(arms["none"])]:
            masks.append(dict(provider=provider, repo_id=repo, task_id=task, position=position,
                memory_cell_id=arms["memory"]["cell_id"], none_cell_id=arms["none"]["cell_id"],
                same_environment_clean_pair=False, causal_or_clean_paired_gain_eligible=False))
    require(len(masks) == 1 and masks[0]["provider"] == "codex" and
        masks[0]["repo_id"] == "matplotlib" and masks[0]["task_id"] == "seq-22865" and
        masks[0]["position"] == 2 and contract.get("cross_environment_pair_masks") == masks,
        "cross-environment MPL p02 pair cannot become a clean gain pair")
    return expected, masks


def build_report(contract, evidence):
    require(contract["original_collector_complete"] is False and contract["first_append_collector_complete"] is False,
        "prior incomplete contracts cannot be promoted to complete")
    universe = contract["original_primary_universe"]
    require(type(universe) is list and len(universe) == 200, "fixed original200 required")
    keys = [key(a) for a in universe]
    require(len(set(keys)) == 200, "duplicate original primary assignment")
    expected = dict(zip(keys, universe))
    protected = contract["protected_started_keys"]
    require(protected == keys[:165] and contract["new_primary_keys"] == keys[165:] and
        len(set(contract["new_primary_keys"])) == 35, "protected165/unstarted35 order or cover changed")
    epochs = contract["historical_source_epochs"]
    require(type(epochs) is list and len(epochs) == len(set(epochs)) == 5 and all(is_hash(e) for e in epochs) and
        is_hash(contract["new_source_epoch"]) and contract["new_source_epoch"] not in epochs and
        contract["historical_assignment_epochs"] == {k: epochs[0 if i < 12 else 1 if i < 20 else 2 if i < 49 else 3 if i < 123 else 4] for i, k in enumerate(protected)} and
        all(a["provider"] == "codex" and a["repo_id"] == "pytest" for a in universe[:20]) and
        all(a["provider"] == "claude" and a["repo_id"] == "pytest" for a in universe[20:40]) and
        all(a["provider"] == "codex" and a["repo_id"] == "pylint" for a in universe[40:60]) and
        all(a["provider"] == "claude" and a["repo_id"] == "pylint" for a in universe[60:80]) and
        all(a["provider"] == "codex" and a["repo_id"] == "scikit-learn" for a in universe[80:100]) and
        all(a["provider"] == "claude" and a["repo_id"] == "scikit-learn" for a in universe[100:120]) and
        all(a["provider"] == "codex" and a["repo_id"] == "matplotlib" for a in universe[120:123]) and
        universe[122]["cell_id"] == "p02-memory-seq-22865" and universe[123]["cell_id"] == "p02-none-seq-22865" and
        all(a["provider"] == "codex" and a["repo_id"] == "astropy" for a in universe[160:180]) and
        all(a["provider"] == "claude" and a["repo_id"] == "astropy" for a in universe[180:]) and
        universe[164]["cell_id"] == "p03-none-seq-14182" and universe[165]["cell_id"] == "p03-memory-seq-14182",
        "protected165 must retain separate12/8/29/74/42 epochs and the exact Astropy suffix")
    environment_policies, environment_masks = environment_contract(contract, universe)
    old = index_records(evidence["old_records"], expected, contract["historical_assignment_epochs"])
    require(list(old) == protected and all(r["started"] for r in old.values()), "old165 actual observations omitted")
    prior_replay_valid(contract, evidence, old)
    unknown_keys = contract["permanent_unknown_keys"]
    require(type(unknown_keys) is list and len(set(unknown_keys)) == len(unknown_keys) == 5 and set(unknown_keys) <= set(old) and
        [old[k]["assignment"]["cell_id"] for k in unknown_keys] == ["p06-none-seq-8399", "p10-none-seq-10356", "p05-none-seq-6903", "p02-memory-seq-22865", "p03-none-seq-14182"],
        "five permanent infrastructure UNKNOWN identities required")
    for identity in unknown_keys:
        row = old[identity]
        require(row["raw_status"] == "infrastructure_failed" and row["proof_valid"] is False and
            row["formal_evidence_valid"] is False and row["target_pass"] is row["regression_pass"] is None and
            row["cleanup_proven"] is True and row.get("administrative_admission") is True and
            valid_ref(row.get("administrative_certificate")), "infrastructure UNKNOWN lacks administrative provenance or became formal")
    require(all(old[k]["assignment"]["arm"] == "none" for k in unknown_keys[:3]) and
        old[unknown_keys[3]]["assignment"]["arm"] == "memory" and
        old[unknown_keys[3]].get("historical_unknown_kind") == "candidate_integrity_rejection",
        "integrity rejection must remain its own historical class, not a CLI failure")
    astropy_stop = old[unknown_keys[4]]
    require(astropy_stop["assignment"]["arm"] == "none" and
        astropy_stop["assignment"]["repo_id"] == "astropy" and
        astropy_stop.get("historical_unknown_kind") == "native_cli_capacity" and
        not astropy_stop.get("memory_written") and not astropy_stop.get("memory_admitted") and
        not astropy_stop.get("produced_cards") and administrative_unknown(astropy_stop),
        "Astropy capacity stop must remain a scoped administrative UNKNOWN")
    budget_keys = contract.get("proven_budget_unknown_keys")
    require(type(budget_keys) is list and len(budget_keys) == 1 and budget_keys[0] in old and
        old[budget_keys[0]]["assignment"]["provider"] == "claude" and
        old[budget_keys[0]]["assignment"]["repo_id"] == "pylint" and
        old[budget_keys[0]]["assignment"]["cell_id"] == "p07-none-seq-7114" and
        not set(budget_keys) & set(unknown_keys), "one exact historical proven-budget UNKNOWN required")
    budget = old[budget_keys[0]]
    require(budget["proof_valid"] is True and budget["formal_evidence_valid"] is False and
        budget.get("budget_stop_proven") is True and budget["cleanup_proven"] is True and
        budget["target_pass"] is budget["regression_pass"] is None and
        not budget.get("administrative_admission") and not budget.get("memory_written") and
        not budget.get("memory_admitted") and not budget.get("produced_cards"),
        "proven budget stop cannot become formal, invalid proof or administrative CLI admission")
    missing_old = set(unknown_keys) | set(budget_keys)
    require(sum(observed(r) for r in old.values()) == 159 and
        all(observed(r) for k, r in old.items() if k not in missing_old), "all159 actual formal observations must remain")
    new = index_records(evidence.get("new_records", []), expected, contract["new_source_epoch"])
    require(not set(new) & set(old) and list(new) == keys[165:165 + len(new)],
        "started primary retried or untouched order changed")
    all_records = {**old, **new}
    require(all(r.get("environment_policy") == environment_policies[k] for k, r in all_records.items()),
        "record environment policy differs from its actual bound assignment")
    cards = card_index(all_records)
    old_card_ids = {i for i, card in cards.items() if card["source_assignment_key"] in old}
    restored = contract.get("restored_card_ids")
    checkpoint = contract.get("checkpoint_ref")
    allowed_astropy = [card["card_id"] for card in cards.values()
        if card["source_assignment_key"] in old and card["source"]["provider"] == "codex"
        and card["source"]["repo_id"] == "astropy" and card["source"]["position"] in (1, 2)]
    require(type(restored) is list and len(restored) == 2
        and restored == allowed_astropy and evidence.get("restored_cards_for_new_segment") == restored
        and evidence.get("restoration_proven") is True and valid_ref(checkpoint)
        and evidence.get("checkpoint_ref") == checkpoint,
        "Astropy suffix requires exactly two independently proven own earlier cards")
    matplotlib_ids = contract.get("previous_matplotlib_restored_card_ids")
    matplotlib_checkpoint = contract.get("previous_matplotlib_checkpoint_ref")
    allowed_matplotlib = [card["card_id"] for card in cards.values()
        if card["source_assignment_key"] in set(keys[:123])
        and card["source"]["provider"] == "codex" and card["source"]["repo_id"] == "matplotlib"
        and card["source"]["position"] == 1]
    require(type(matplotlib_ids) is list and len(matplotlib_ids) == 1
        and matplotlib_ids == allowed_matplotlib and valid_ref(matplotlib_checkpoint)
        and evidence.get("previous_matplotlib_restoration_proven") is True
        and evidence.get("previous_matplotlib_restored_card_ids") == matplotlib_ids
        and evidence.get("previous_matplotlib_checkpoint_ref") == matplotlib_checkpoint,
        "archived Matplotlib continuation requires its original one-card restoration proof")
    verify_lineage(old, cards, set(matplotlib_ids), set(keys[:123]))
    verify_lineage(all_records, cards, set(restored), set(old))
    complete_jobs = jobs_closed(contract, evidence, new)
    rows = []
    for identity, assignment in zip(keys, universe):
        record = all_records.get(identity)
        formal = observed(record)
        rows.append({**assignment_identity(assignment), "assignment_key": identity,
            "source_epoch": record["source_epoch"] if record else contract["new_source_epoch"],
            "environment_policy": environment_policies[identity],
            "expected_environment_policy": environment_policies[identity],
            "origin": "protected_prior_segment" if identity in old else "new_continuation",
            "started": bool(record and record["started"]), "raw_status": record.get("raw_status", "not_recorded") if record else "not_recorded",
            "formal_evidence_valid": formal, "target_status": label(record["target_pass"]) if formal else "UNKNOWN",
            "regression_status": label(record["regression_pass"]) if formal else "UNKNOWN",
            "memory_written": bool(record and record.get("memory_written")),
            "memory_admitted": bool(record and record.get("memory_admitted")),
            "raw_memory_written": record.get("raw_memory_written", record.get("memory_written")) if record else None,
            "raw_memory_admitted": record.get("raw_memory_admitted", record.get("memory_admitted")) if record else None,
            "selected_card_count": len(record.get("selected_card_ids", [])) if record else 0,
            "two_role_delivery_proven": bool(record and record.get("two_role_delivery_proven")),
            "run_id": record.get("run_id") if record else None,
            "cost": record.get("cost", {}) if record else {}})
    attempted, formal_count = sum(r["started"] for r in rows), sum(r["formal_evidence_valid"] for r in rows)
    require(formal_count <= 194, "permanent UNKNOWN gained a formal score")
    missing_epochs = contract.get("additional_epoch_evidence_missing", [])
    verified = (complete_jobs and len(new) == 35 and attempted == 200 and not missing_epochs and
        all(r["cleanup_proven"] and ((r["proof_valid"] and (observed(r) or r.get("budget_stop_proven"))) or administrative_unknown(r)) for r in new.values()))
    metrics, by_repo, pairs, paired = {}, {}, [], {}
    def summarize(group):
        return {"planned": len(group), "started": sum(r["started"] for r in group),
            "formal": sum(r["formal_evidence_valid"] for r in group),
            "started_unknown": sum(r["started"] and not r["formal_evidence_valid"] for r in group),
            "not_started": sum(not r["started"] for r in group),
            "target": {s: sum(r["target_status"] == s for r in group) for s in STATES},
            "regression": {s: sum(r["regression_status"] == s for r in group) for s in STATES},
            "memory_written": sum(r["memory_written"] for r in group), "memory_admitted": sum(r["memory_admitted"] for r in group),
            "writeback_status_unobserved": sum(r["raw_memory_written"] is None for r in group),
            "nonempty_selected_cells": sum(r["selected_card_count"] > 0 for r in group),
            "nonempty_two_role_delivery_proven_cells": sum(r["two_role_delivery_proven"] for r in group)}
    for provider in ("codex", "claude"):
        metrics[provider] = {arm: summarize([r for r in rows if r["provider"] == provider and r["arm"] == arm]) for arm in ("none", "memory")}
        by_repo[provider] = {repo: {arm: summarize([r for r in rows if r["provider"] == provider and r["repo_id"] == repo and r["arm"] == arm])
            for arm in ("none", "memory")} for repo in dict.fromkeys(r["repo_id"] for r in rows)}
        groups = {}
        for row in [r for r in rows if r["provider"] == provider]:
            groups.setdefault((row["repo_id"], row["scenario_id"], row["task_id"], row["position"]), {})[row["arm"]] = row
        for identity, arms in groups.items():
            require(set(arms) == {"none", "memory"}, "paired arm identity missing")
            cls = PAIR_LABELS[(arms["memory"]["target_status"], arms["none"]["target_status"])]
            same_environment = arms["memory"]["environment_policy"] == arms["none"]["environment_policy"]
            same_source = arms["memory"]["source_epoch"] == arms["none"]["source_epoch"]
            clean_pair = same_environment and same_source and "unknown" not in cls
            pairs.append({"provider": provider, "repo_id": identity[0], "task_id": identity[2], "position": identity[3],
                "memory_target": arms["memory"]["target_status"], "none_target": arms["none"]["target_status"],
                "memory_environment_policy": arms["memory"]["environment_policy"],
                "none_environment_policy": arms["none"]["environment_policy"],
                "same_environment_clean_pair": same_environment,
                "memory_source_epoch": arms["memory"]["source_epoch"],
                "none_source_epoch": arms["none"]["source_epoch"],
                "same_source_epoch": same_source,
                "causal_or_clean_paired_gain_eligible": clean_pair,
                "target_pair_class": cls, "observed_memory_advantage": clean_pair and cls == "memory_pass_none_fail",
                "observed_none_advantage": clean_pair and cls == "memory_fail_none_pass",
                "missingness_not_test_gain": "unknown" in cls,
                "causal_memory_effect_claimed": False})
        counts = Counter(p["target_pair_class"] for p in pairs if p["provider"] == provider)
        paired[provider] = {"planned_pairs": len(groups), "classes": {c: counts[c] for c in PAIR_LABELS.values()},
            "observed_pass_fail_advantage_pairs": sum(p["observed_memory_advantage"] for p in pairs if p["provider"] == provider),
            "observed_fail_pass_disadvantage_pairs": sum(p["observed_none_advantage"] for p in pairs if p["provider"] == provider),
            "cross_environment_pairs": sum(not p["same_environment_clean_pair"] for p in pairs if p["provider"] == provider),
            "cross_source_epoch_pairs": sum(not p["same_source_epoch"] for p in pairs if p["provider"] == provider),
            "planned_PASS_count_difference": metrics[provider]["memory"]["target"]["PASS"] - metrics[provider]["none"]["target"]["PASS"],
            "PASS_difference_is_causal_or_gain_estimate": False}
    return {"schema": SCHEMA, "status": VERIFIED if verified else INCOMPLETE,
        "descriptive_coverage_verified": verified, "original005_status": "STOPPED_REQUIRES_AUDIT",
        "first_append_status": "STOPPED_REQUIRES_AUDIT", "prior_collectors_complete_verified": False,
        "original_contract_COMPLETE_VERIFIED": False, "primary_planned": 200, "primary_started": attempted,
        "formal_observed": formal_count, "formal_possible_upper_bound": 194, "protected_permanent_infrastructure_unknown": 5,
        "protected_candidate_integrity_unknown": 1,
        "protected_proven_budget_unknown": 1,
        "permanent_infrastructure_unknown": sum(administrative_unknown(r) for r in all_records.values()),
        "proven_budget_unknown": sum(r.get("budget_stop_proven") is True and not observed(r) for r in all_records.values()),
        "new_primary_started": sum(r["started"] for r in new.values()),
        "partial_started_count_is_observed_record_lower_bound": not verified,
        "qualification_rows_in_primary_denominator": 0, "primary_retries": 0,
        "historical_source_epochs": contract["historical_source_epochs"], "new_source_epoch": contract["new_source_epoch"],
        "environment_policy_by_assignment": environment_policies,
        "cross_environment_pair_masks": environment_masks,
        "cross_source_pair_masks": [p for p in pairs if not p["same_source_epoch"]],
        "environment_policy_counts": dict(Counter(environment_policies.values())),
        "additional_epoch_evidence_missing": missing_epochs, "unsupported_or_missing_epochs_force_incomplete": True,
        "full_historical_dependency_reproduction_claimed": False, "fully_blind_environment_helper": False,
        "causal_memory_effect_established": False, "semantic_memory_use": "UNKNOWN",
        "memory_history": {"retained_prior_admitted_cards": len(old_card_ids),
            "first_append_restored_old_cards_not_new_writebacks": 6, "new_segment_restored_cards": len(restored),
            "prior_continuation004_restored_cards_not_new_writebacks": 4,
            "prior_continuation006_matplotlib_restored_cards_not_new_writebacks": len(matplotlib_ids),
            "new_written_cells": sum(bool(r.get("memory_written")) for r in new.values()),
            "new_admitted_cards": sum(bool(r.get("memory_admitted")) for r in new.values()),
            "cumulative_admitted_history_cards": len(cards), "selected_is_semantic_use": False},
        "metrics": metrics, "by_repository": by_repo, "pairs": pairs, "paired_summary": paired, "rows": rows,
        "declared_cost_policy": {"solver_seconds_shared_implementation_review": 900, "capture_seconds_separate": 90,
            "effort": "medium", "equal_total_cost_claimed": False, "billed_money_not_retained": "UNKNOWN"},
        "stop_policy": "Approved, independently closed unscored native CLI failures retain UNKNOWN with actual administrative certificates. Evidence/cleanup/auth or known systemic failures still stop. Never retry started primary.",
        "limitations": ["Old4 plus six new5 model-source layers are explicitly separate; logger and gateway observation fixes prevent a single-clean-epoch causal interpretation.",
            "Matplotlib old3 and prospective37 diagnostic-isolation environments differ; cross-environment p02 is never a clean paired gain.",
            "Astropy p03 straddles source epochs; the capacity-stopped NONE remains unscored and supplies no test gain.",
            "UNKNOWN is not test FAIL. Planned PASS-count differences can reflect missingness.",
            "Old4 remains sealed and separately displayed, not reaudited or pooled.",
            "Current-pinned auxiliary metadata dependencies have unknown historical versions; no complete historical dependency reproduction is claimed."]}
