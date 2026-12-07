"""Synthetic metadata only; no runtime, historical payload or provider imports."""
import copy
import socket
import subprocess
import unittest
from unittest.mock import patch

from tools.rsi_memory_study import descriptive_coverage_v2 as c

OLD, FIRST, THIRD, FOURTH, NEW = "a" * 64, "b" * 64, "d" * 64, "e" * 64, "c" * 64
REPOS = ("pytest", "pylint", "scikit-learn", "matplotlib", "astropy")


def fixture():
    universe, records, state = [], [], {}
    for repo in REPOS:
        for provider in ("codex", "claude"):
            for position in range(1, 11):
                for arm in (("none", "memory") if position % 2 else ("memory", "none")):
                    task = {6: "8399", 10: "10356"}.get(position, str(position)) if repo == "pytest" else ({5: "6903", 7: "7114"}.get(position, str(position)) if repo == "pylint" else ("22865" if repo == "matplotlib" and position == 2 else str(position)))
                    universe.append(dict(provider=provider, repo_id=repo, original_job_id=provider + "-" + repo,
                        cell_id=f"p{position:02d}-{arm}-seq-{task}", scenario_id="synthetic-" + repo,
                        task_id="seq-" + task, position=position, arm=arm,
                        role="source" if arm == "memory" else "target", repetition=1,
                        family=repo + "-sequence", dataset="development"))
    for index, assignment in enumerate(universe):
        epoch = OLD if index < 12 else FIRST if index < 20 else THIRD if index < 49 else FOURTH if index < 123 else NEW
        protected = index < 123
        failed = index in (11, 19, 48, 122)
        budget = index == 72
        unknown = failed or budget
        target = not (assignment["provider"] == "codex" and assignment["repo_id"] == "pytest" and assignment["arm"] == "memory" and assignment["position"] in (7, 10))
        identity = c.key(assignment)
        history = state.setdefault((assignment["provider"], assignment["repo_id"]), [])
        bank = list(history) if assignment["arm"] == "memory" else []
        selected = bank[-2:]
        record = dict(assignment=assignment, source_epoch=epoch, run_id="synthetic-" + identity,
            started=True, raw_status="infrastructure_failed" if failed else "wall_timeout" if budget else "completed",
            proof_valid=not failed, formal_evidence_valid=not unknown,
            target_pass=None if unknown else target, regression_pass=None if unknown else True,
            cleanup_proven=True, budget_stop_proven=budget, memory_written=False,
            memory_admitted=False, capture_proven=False, capture_cleanup_proven=True,
            produced_cards=[], bank_before_card_ids=bank, selected_card_ids=selected,
            deliveries=[], two_role_delivery_proven=bool(selected),
            bank_size_before=len(bank), bank_size_after=len(bank))
        for role in ("implementation", "review") if selected else ():
            actual_input = c.digest((identity, role, selected))
            record["deliveries"].append(dict(role=role, selected_card_ids=selected,
                packet_sha256=c.digest(selected), packet_bytes=100, delivery_proven=True,
                packet_bound_to_actual_input=True, recorded_input_sha256=actual_input,
                actual_native_input_sha256=actual_input, recorded_input_bytes=200,
                actual_native_input_bytes=200))
        admit = not unknown and assignment["arm"] == "memory" and target and (assignment["position"] <= (10 if (assignment["provider"], assignment["repo_id"]) == ("codex", "pytest") else 8 if assignment["repo_id"] == "pytest" else 10 if (assignment["provider"], assignment["repo_id"]) == ("codex", "pylint") else 2))
        if admit:
            card_id = "card-" + identity
            card = dict(card_id=card_id, source_assignment_key=identity, source_epoch=epoch,
                content_sha256=c.digest((identity, "semantic")), body_sha256=c.digest((identity, "blob")), body_bytes=120)
            record.update(memory_written=True, memory_admitted=True, capture_proven=True,
                produced_cards=[card], bank_size_after=len(bank) + 1)
            history.append(card_id)
        if failed:
            record.update(administrative_admission=True, administrative_certificate={"path": "synthetic/capacity-certificate.json" if index == 48 else "synthetic/original-stop.json", "sha256": c.digest("capacity" if index == 48 else "old-stop")})
        if index == 122:
            record.update(historical_unknown_kind="candidate_integrity_rejection", raw_memory_written=None, raw_memory_admitted=None)
        record["environment_policy"] = (c.MPL_ORIGINAL if protected else c.MPL_ISOLATED) if assignment["repo_id"] == "matplotlib" else c.UNCHANGED
        records.append(record)
    keys = [c.key(a) for a in universe]
    jobs = [dict(job_id=p + "-qualification", provider=p, kind="qualification", expected_count=3,
        assignment_keys=[p + "/qualification/" + kind for kind in ("memory", "read", "none")])
        for p in ("codex", "claude")]
    for repo in REPOS:
        for provider in ("codex", "claude"):
            if repo not in ("matplotlib", "astropy"):
                continue
            jobs.append(dict(job_id=provider + "-" + repo, provider=provider, kind="primary", expected_count=17 if (provider, repo) == ("codex", "matplotlib") else 20,
                assignment_keys=[identity for identity, a in zip(keys, universe)
                    if a["provider"] == provider and a["repo_id"] == repo and identity in keys[123:]]))
    results = []
    for job in jobs:
        result = dict(job_id=job["job_id"], source_epoch=NEW, assignment_keys=job["assignment_keys"],
            closed_verified=True, observed_count=job["expected_count"], source_unchanged=True,
            argv_verified=True, owned_process_wait_verified=True, returncode=0)
        if job["kind"] == "qualification":
            result.update(qualification_gate_passed=True, qualification_records=[dict(kind=kind,
                proof_valid=True, formal_evidence_valid=True, target_pass=True, regression_pass=True,
                cleanup_proven=True, memory_admitted=kind == "memory", capture_proven=True,
                selected_card_count=int(kind == "read"), two_role_delivery_proven=kind == "read")
                for kind in ("memory", "read", "none")])
        results.append(result)
    replay_records = [dict(assignment={k:v for k,v in r["assignment"].items() if k not in ("provider","repo_id","original_job_id")},
        provider=r["assignment"]["provider"],repo_id=r["assignment"]["repo_id"],run_id=r["run_id"], source_epoch=r["source_epoch"],
        saved_non_source_proof_equal=True if r["proof_valid"] else None,
        proof={k: r[k] for k in ("proof_valid", "formal_evidence_valid", "target_pass", "regression_pass", "budget_stop_proven")},
        administrative_admission=r.get("administrative_admission", False), administrative_certificate=r.get("administrative_certificate"))
        for r in records[:123]]
    certificates = [dict(source_epoch_sha256=epoch, archive_source_count=count, records=rows,
        historical_dependency_reproduction_complete=False, auxiliary_dependencies=[dict(
            module="tools.production_runtime_image.admission", historical_sha256=None,
            metadata_provenance="CURRENT_PINNED_ONLY")])
        for epoch, count, rows in ((OLD, 340, replay_records[:12]), (FIRST, 342, replay_records[12:20]), (THIRD, 343, replay_records[20:49]), (FOURTH, 344, replay_records[49:]))]
    replay = dict(proof_valid=True, issues=[], model_calls=0, metadata_audit_children=5,
        source_epochs=[OLD, FIRST, THIRD, FOURTH], guard_denied_attempts={"unselected_scenario_io": 0, "process_or_socket": 0},
        historical_certificates=certificates, records=replay_records)
    contract = dict(original_collector_complete=False, first_append_collector_complete=False,
        original_primary_universe=universe, protected_started_keys=keys[:123], new_primary_keys=keys[123:],
        historical_assignment_epochs={k: OLD if i < 12 else FIRST if i < 20 else THIRD if i < 49 else FOURTH for i, k in enumerate(keys[:123])},
        historical_source_epochs=[OLD, FIRST, THIRD, FOURTH], permanent_unknown_keys=[keys[11], keys[19], keys[48], keys[122]],
        proven_budget_unknown_keys=[keys[72]],
        new_source_epoch=NEW, new_jobs=jobs, additional_epoch_evidence_missing=[])
    evidence = dict(old_records=records[:123], new_records=records[123:], historical_replay=replay,
        historical_replay_fresh=True, restored_cards_for_new_segment=[], job_results=results,
        execution=dict(closed_verified=True, source_unchanged=True, new_job_count=6,
            all_owned_children_closed=True, automatic_retries=0))
    restored = [r["produced_cards"][0]["card_id"] for r in records[120:123] if r["memory_admitted"]]
    checkpoint_ref = {"path": "synthetic/checkpoint.json", "sha256": c.digest("checkpoint")}
    contract.update(restored_card_ids=restored, checkpoint_ref=checkpoint_ref)
    evidence.update(restored_cards_for_new_segment=restored, restoration_proven=True, checkpoint_ref=checkpoint_ref)
    policies = {c.key(r["assignment"]): r["environment_policy"] for r in records}
    contract.update(environment_policy_by_assignment=policies, cross_environment_pair_masks=[dict(provider="codex",repo_id="matplotlib",task_id="seq-22865",position=2,memory_cell_id="p02-memory-seq-22865",none_cell_id="p02-none-seq-22865",same_environment_clean_pair=False,causal_or_clean_paired_gain_eligible=False)])
    return contract, evidence


class Remaining77CoverageTests(unittest.TestCase):
    def setUp(self):
        self.stack = __import__("contextlib").ExitStack()
        for method in ((subprocess, "Popen"), (subprocess, "run"), (socket, "socket"), (socket, "create_connection")):
            self.stack.enter_context(patch.object(*method, side_effect=AssertionError("synthetic metadata cannot create an actor")))
        self.addCleanup(self.stack.close)
        self.contract, self.evidence = fixture()
    def report(self): return c.build_report(self.contract, self.evidence)
    def rejects(self):
        with self.assertRaises((c.ContractError, KeyError)): self.report()
    def test_full_123_plus77_exact200_195_formal(self):
        r=self.report()
        self.assertEqual((r["status"],r["primary_started"],r["formal_observed"],r["new_primary_started"]),(c.VERIFIED,200,195,77))
        self.assertEqual(r["permanent_infrastructure_unknown"],4)
        self.assertFalse(r["original_contract_COMPLETE_VERIFIED"])
        self.assertEqual(r["memory_history"]["new_segment_restored_cards"],1)
    def test_pre_main_retains123_118_formal_unknown5(self):
        self.evidence.update(new_records=[],job_results=[],execution={})
        r=self.report()
        self.assertEqual((r["status"],r["primary_started"],r["formal_observed"]),(c.INCOMPLETE,123,118))
        self.assertEqual(r["rows"][48]["target_status"],"UNKNOWN")
        self.assertEqual(r["rows"][123]["raw_status"],"not_recorded")
    def test_capacity_admin_admission_is_not_formal_or_gain(self):
        r=self.report(); row=r["rows"][48]
        self.assertFalse(row["formal_evidence_valid"])
        self.assertEqual((row["target_status"],row["regression_status"]),("UNKNOWN","UNKNOWN"))
        pair=next(p for p in r["pairs"] if p["provider"]=="codex" and p["repo_id"]=="pylint" and p["position"]==5)
        self.assertFalse(pair["observed_memory_advantage"])
        self.assertTrue(pair["missingness_not_test_gain"])
    def test_capacity_requires_administrative_certificate(self):
        self.evidence["old_records"][48]["administrative_certificate"]["sha256"]="invalid"
        self.rejects()
    def test_capacity_saved_proof_cannot_be_promoted(self):
        self.evidence["old_records"][48]["proof_valid"]=True
        self.rejects()
    def test_capacity_cannot_be_scored_or_cleanup_unproven(self):
        for change in ({"target_pass":False},{"cleanup_proven":False},{"administrative_admission":False}):
            self.contract,self.evidence=fixture();self.evidence["old_records"][48].update(change);self.rejects()
    def test_admin_certificate_must_match_fresh_replay(self):
        self.evidence["historical_replay"]["records"][48]["administrative_certificate"]={"path":"foreign.json","sha256":"e"*64}
        self.rejects()
    def test_rejects_any_old_primary_retry(self):
        r=copy.deepcopy(self.evidence["old_records"][48]);r["source_epoch"]=NEW
        self.evidence["new_records"].insert(0,r);self.rejects()
    def test_rejects_unstarted_order_skip(self):
        self.evidence["new_records"].pop(0);self.rejects()
    def test_rejects_epoch_relabel_or_cached_replay(self):
        self.evidence["old_records"][20]["source_epoch"]=FIRST;self.rejects()
        self.contract,self.evidence=fixture();self.evidence["historical_replay_fresh"]=False;self.rejects()
    def test_five_fresh_archived_children_required(self):
        self.evidence["historical_replay"]["metadata_audit_children"]=4;self.rejects()
    def test_old_verdict_cannot_change_after_replay(self):
        self.evidence["old_records"][0]["target_pass"]=False;self.rejects()
    def test_rejects_missing_or_foreign_checkpoint_cards(self):
        self.evidence["restored_cards_for_new_segment"].pop();self.rejects()
        self.contract,self.evidence=fixture();self.evidence["restored_cards_for_new_segment"][0]=self.evidence["old_records"][1]["produced_cards"][0]["card_id"];self.rejects()
    def test_restoration_requires_real_witness_and_pin(self):
        self.evidence["restoration_proven"]=False;self.rejects()
        self.contract,self.evidence=fixture();self.evidence["checkpoint_ref"]["sha256"]="invalid";self.rejects()
    def test_none_cannot_receive_bank_or_selection(self):
        r=next(r for r in self.evidence["new_records"] if r["assignment"]["arm"]=="none")
        r["selected_card_ids"]=["foreign"];self.rejects()
    def test_same_future_card_and_bank_skip_rejected(self):
        r=next(r for r in self.evidence["new_records"] if r["produced_cards"]);r["bank_before_card_ids"]=[r["produced_cards"][0]["card_id"]];self.rejects()
    def test_both_actual_role_inputs_must_match(self):
        r=next(r for r in self.evidence["new_records"] if r["deliveries"])
        r["deliveries"][1]["actual_native_input_sha256"]="0"*64;self.rejects()
    def test_cannot_claim_two_roles_with_missing_review(self):
        r=next(r for r in self.evidence["new_records"] if r["deliveries"]);r["deliveries"].pop();self.rejects()
    def test_semantic_and_blob_hash_checked_independently(self):
        card=self.evidence["old_records"][41]["produced_cards"][0]
        self.assertNotEqual(card["content_sha256"],card["body_sha256"]);card["body_sha256"]="bad";self.rejects()
    def test_admission_requires_dualpass(self):
        r=next(r for r in self.evidence["new_records"] if r["memory_admitted"]);r["regression_pass"]=False;self.rejects()
    def test_primary_cannot_start_before_new_q6(self):
        self.evidence["job_results"][1]["qualification_records"][2]["target_pass"]=False;self.rejects()
    def test_closed_jobs_require_actual_wait_and_all_records(self):
        self.evidence["job_results"][2]["owned_process_wait_verified"]=False;self.rejects()
        self.contract,self.evidence=fixture();self.evidence["new_records"].pop();self.rejects()
    def test_proven_budget_unknown_stays_unknown(self):
        self.evidence["new_records"][-1].update(formal_evidence_valid=False,target_pass=None,regression_pass=None,budget_stop_proven=True,raw_status="budget_stopped")
        r=self.report();self.assertEqual((r["status"],r["formal_observed"]),(c.VERIFIED,194))
    def test_regression_is_independent_of_target(self):
        r=next(r for r in self.evidence["new_records"] if r["assignment"]["repo_id"]=="matplotlib" and r["assignment"]["provider"]=="claude" and r["assignment"]["arm"]=="memory" and r["assignment"]["position"]==3)
        r["regression_pass"]=False
        rr=next(x for x in self.report()["rows"] if x["assignment_key"]==c.key(r["assignment"]))
        self.assertEqual((rr["target_status"],rr["regression_status"]),("PASS","FAIL"))
    def test_evidence_missing_keeps_incomplete(self):
        self.contract["additional_epoch_evidence_missing"]=["missing"]
        self.assertEqual(self.report()["status"],c.INCOMPLETE)
    def test_historical_aux_unknown_cannot_be_fabricated(self):
        self.evidence["historical_replay"]["historical_certificates"][2]["auxiliary_dependencies"][0]["historical_sha256"]="a"*64;self.rejects()
    def test_fresh_replay_guard_violation_rejected(self):
        self.evidence["historical_replay"]["guard_denied_attempts"]["unselected_scenario_io"]=1;self.rejects()
    def test_job_layout_cannot_retry_old_pytest(self):
        self.contract["new_jobs"][2]["job_id"]="codex-pytest";self.rejects()
    def test_current_eligible_cli_unknown_requires_certificate_and_no_score(self):
        # This synthetic case exercises only coverage; the IO adapter must verify the actual certificate.
        r=self.evidence["new_records"][-1]
        r.update(proof_valid=False,formal_evidence_valid=False,target_pass=None,regression_pass=None,
            raw_status="infrastructure_failed",administrative_admission=True,
            administrative_certificate={"path":"synthetic/new-unknown.json","sha256":c.digest("new")})
        report=self.report()
        self.assertEqual((report["status"],report["formal_observed"]),(c.VERIFIED,194))
        r["administrative_certificate"]["sha256"]="bad";self.rejects()
    def test_cleanup_missing_on_current_cli_unknown_cannot_be_admitted(self):
        r=self.evidence["new_records"][-1]
        r.update(proof_valid=False,formal_evidence_valid=False,target_pass=None,regression_pass=None,
            raw_status="infrastructure_failed",cleanup_proven=False,administrative_admission=True,
            administrative_certificate={"path":"synthetic/new-unknown.json","sha256":c.digest("new")})
        self.rejects()
    def test_restored_cards_never_count_as_new_writebacks(self):
        expected=sum(bool(r.get("memory_written")) for r in self.evidence["new_records"])
        history=self.report()["memory_history"]
        self.assertEqual(history["new_written_cells"],expected)
        self.assertEqual(history["retained_prior_admitted_cards"],sum(r["memory_admitted"] for r in self.evidence["old_records"]))
        self.assertEqual(history["new_segment_restored_cards"],1)
    def test_changed_original_assignment_field_is_rejected(self):
        self.evidence["new_records"][0]["assignment"]=dict(self.evidence["new_records"][0]["assignment"],position=999)
        self.rejects()
    def test_unclosed_infrastructure_preserved_incomplete(self):
        self.evidence["new_records"]=self.evidence["new_records"][:3]
        self.evidence["new_records"][-1].update(proof_valid=False,formal_evidence_valid=False,target_pass=None,regression_pass=None,raw_status="infrastructure_failed",bank_size_before=None,bank_size_after=None)
        self.evidence["job_results"]=self.evidence["job_results"][:3];self.evidence["job_results"][-1]["closed_verified"]=False
        self.evidence["execution"]={}
        self.assertEqual(self.report()["status"],c.INCOMPLETE)
    def test_old_budget_proof_is_valid_but_unscored_without_admin(self):
        row=self.evidence["old_records"][72]
        self.assertTrue(row["proof_valid"])
        self.assertFalse(row["formal_evidence_valid"])
        self.assertNotIn("administrative_admission",row)
        r=self.report()
        self.assertEqual(r["rows"][72]["target_status"],"UNKNOWN")
        self.assertEqual(r["protected_proven_budget_unknown"],1)
    def test_budget_unknown_cannot_turn_into_admin_or_invalid_proof(self):
        for update in ({"proof_valid":False},{"budget_stop_proven":False},{"administrative_admission":True,"administrative_certificate":{"path":"fake","sha256":"0"*64}}):
            self.contract,self.evidence=fixture();self.evidence["old_records"][72].update(update);self.rejects()
    def test_replayed_budget_evidence_cannot_be_saved_flags_only(self):
        self.evidence["historical_replay"]["records"][72]["proof"]["budget_stop_proven"]=False
        self.rejects()
    def test_integrity_unknown_cannot_be_called_a_cli_failure(self):
        self.evidence["old_records"][122]["historical_unknown_kind"]="native_cli_failure"
        self.rejects()
    def test_cross_environment_pair_mask_must_remain_false(self):
        r=self.report(); pair=next(p for p in r["pairs"] if p["provider"]=="codex" and p["repo_id"]=="matplotlib" and p["position"]==2)
        self.assertFalse(pair["same_environment_clean_pair"])
        self.assertFalse(pair["causal_or_clean_paired_gain_eligible"])
        self.assertFalse(pair["observed_memory_advantage"])
        self.assertFalse(pair["observed_none_advantage"])
        self.contract["cross_environment_pair_masks"][0]["same_environment_clean_pair"]=True
        self.rejects()
    def test_environment_policy_map_and_records_cannot_be_relabelled(self):
        self.evidence["old_records"][120]["environment_policy"]=c.MPL_ISOLATED;self.rejects()
        self.contract,self.evidence=fixture()
        self.contract["environment_policy_by_assignment"][c.key(self.evidence["new_records"][0]["assignment"])]=c.MPL_ORIGINAL
        self.rejects()
    def test_matplotlib_environment_counts_are_three_and_thirtyseven(self):
        counts=self.report()["environment_policy_counts"]
        self.assertEqual((counts[c.MPL_ORIGINAL],counts[c.MPL_ISOLATED],counts[c.UNCHANGED]),(3,37,160))
    def test_not_started_and_started_unknown_have_separate_counts(self):
        self.evidence.update(new_records=[],job_results=[],execution={})
        r=self.report()
        self.assertEqual(sum(m["started_unknown"] for v in r["metrics"].values() for m in v.values()),5)
        self.assertEqual(sum(m["not_started"] for v in r["metrics"].values() for m in v.values()),77)
    def test_per_arm_missingness_is_independent_from_actual_failures(self):
        r=self.report()
        self.assertEqual(sum(v["memory"]["started_unknown"] for v in r["metrics"].values()),1)
        self.assertEqual(sum(v["none"]["started_unknown"] for v in r["metrics"].values()),4)
    def test_raw_unobserved_memory_writeback_is_not_overwritten_false(self):
        r=self.report()["rows"][122]
        self.assertIsNone(r["raw_memory_written"])
        self.assertIsNone(r["raw_memory_admitted"])
        self.assertFalse(r["memory_written"])
        self.assertFalse(r["memory_admitted"])
    def test_actual_public9_archived_assignment_keeps_external_context(self):
        actual=self.evidence["historical_replay"]["records"][0]
        self.assertEqual(len(actual["assignment"]),9)
        self.assertNotIn("original_job_id",actual["assignment"])
        self.assertEqual(c.historical_identity(actual),c.key(self.evidence["old_records"][0]["assignment"]))
        self.assertEqual(self.report()["status"],c.VERIFIED)
    def test_historical_context_or_public_identity_cannot_change(self):
        for field,value in (("provider","claude"),("repo_id","foreign")):
            self.contract,self.evidence=fixture()
            self.evidence["historical_replay"]["records"][0][field]=value
            self.rejects()
        self.contract,self.evidence=fixture()
        self.evidence["historical_replay"]["records"][0]["assignment"]["role"]="source"
        self.rejects()
    def test_full_historical_assignment_cannot_contradict_outer_context(self):
        actual=self.evidence["historical_replay"]["records"][0]
        actual["assignment"]=dict(self.evidence["old_records"][0]["assignment"],provider="claude")
        self.rejects()

if __name__ == "__main__": unittest.main()
