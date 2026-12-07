"""Exercise the Astropy continuation boundary with synthetic metadata only."""

import unittest

from tests.unit import test_c5_descriptive_coverage_v2 as BASE_FIXTURE
from tools.rsi_memory_study import descriptive_coverage_v3 as coverage

NEXT_EPOCH = "f" * 64


def make_c7_fixture():
    contract, evidence = BASE_FIXTURE.fixture()
    universe = contract["original_primary_universe"]
    records = evidence["old_records"] + evidence["new_records"]
    for i in (164, 165):
        assignment = universe[i]
        assignment["task_id"] = "seq-14182"
        assignment["cell_id"] = f'p03-{assignment["arm"]}-seq-14182'

    keys = [coverage.key(row) for row in universe]
    stop = records[164]
    stop.update(
        raw_status="infrastructure_failed", proof_valid=False, formal_evidence_valid=False,
        target_pass=None, regression_pass=None, raw_memory_written=None, raw_memory_admitted=None,
        historical_unknown_kind="native_cli_capacity", administrative_admission=True,
        administrative_certificate={"path": "synthetic/astropy-capacity.json", "sha256": coverage.digest("capacity")},
    )
    for record in records[165:]:
        record["source_epoch"] = NEXT_EPOCH
        for card in record["produced_cards"]:
            card["source_epoch"] = NEXT_EPOCH

    history = evidence["historical_replay"]
    archived = []
    for record in records[123:165]:
        assignment = record["assignment"]
        archived.append({
            "assignment": {key: value for key, value in assignment.items()
                           if key not in ("provider", "repo_id", "original_job_id")},
            "provider": assignment["provider"],
            "repo_id": assignment["repo_id"],
            "run_id": record["run_id"],
            "source_epoch": record["source_epoch"],
            "proof": {key: record[key] for key in
                      ("proof_valid", "formal_evidence_valid", "target_pass", "regression_pass")},
            "administrative_admission": record.get("administrative_admission", False),
            "administrative_certificate": record.get("administrative_certificate"),
            "saved_non_source_proof_equal": record["formal_evidence_valid"],
        })
    history["historical_certificates"].append({
        "source_epoch_sha256": BASE_FIXTURE.NEW,
        "archive_source_count": 346,
        "records": archived,
        "nested_metadata_children": 1,
        "historical_dependency_reproduction_complete": False,
    })
    history["records"].extend(archived)
    history["source_epochs"].append(BASE_FIXTURE.NEW)
    history["metadata_audit_children"] = 6

    restored_astropy = [card["card_id"] for record in records[160:164] for card in record["produced_cards"]]
    astropy_checkpoint = {"path": "synthetic/checkpoint-v4.json", "sha256": coverage.digest("astropy checkpoint")}
    contract.update(
        protected_started_keys=keys[:165], new_primary_keys=keys[165:],
        historical_assignment_epochs={key: record["source_epoch"] for key, record in zip(keys[:165], records[:165])},
        historical_source_epochs=list(history["source_epochs"]),
        permanent_unknown_keys=contract["permanent_unknown_keys"] + [keys[164]],
        new_source_epoch=NEXT_EPOCH,
        previous_matplotlib_restored_card_ids=contract["restored_card_ids"],
        previous_matplotlib_checkpoint_ref=contract["checkpoint_ref"],
        restored_card_ids=restored_astropy, checkpoint_ref=astropy_checkpoint,
        environment_policy_by_assignment={key: record["environment_policy"] for key, record in zip(keys, records)},
    )
    jobs = contract["new_jobs"]
    jobs[4].update(expected_count=15, assignment_keys=keys[165:180])
    contract["new_jobs"] = jobs[:2] + jobs[4:]
    results = evidence["job_results"]
    results = results[:2] + results[4:]
    for job, result in zip(contract["new_jobs"], results):
        result.update(source_epoch=NEXT_EPOCH, assignment_keys=job["assignment_keys"], observed_count=job["expected_count"])
    evidence.update(
        old_records=records[:165], new_records=records[165:],
        job_results=results, checkpoint_ref=astropy_checkpoint,
        restored_cards_for_new_segment=restored_astropy,
        previous_matplotlib_restoration_proven=True,
        previous_matplotlib_restored_card_ids=contract["previous_matplotlib_restored_card_ids"],
        previous_matplotlib_checkpoint_ref=contract["previous_matplotlib_checkpoint_ref"],
    )
    evidence["execution"]["new_job_count"] = 4
    return contract, evidence


class AstropyContinuationCoverageTests(unittest.TestCase):
    def setUp(self):
        self.contract, self.evidence = make_c7_fixture()

    def report(self):
        return coverage.build_report(self.contract, self.evidence)

    def test_verifies_exact_165_plus_35_and_preserves_missingness(self):
        report = self.report()
        self.assertEqual((report["status"], report["primary_started"], report["formal_observed"]),
                         (coverage.VERIFIED, 200, 194))
        self.assertEqual(report["permanent_infrastructure_unknown"], 5)
        self.assertEqual(report["proven_budget_unknown"], 1)
        self.assertEqual(report["memory_history"]["new_segment_restored_cards"], 2)
        self.assertEqual(report["memory_history"]["prior_continuation006_matplotlib_restored_cards_not_new_writebacks"], 1)
        pair = next(row for row in report["pairs"] if row["provider"] == "codex" and row["repo_id"] == "astropy"
                    and row["position"] == 3)
        self.assertEqual(pair["none_target"], "UNKNOWN")
        self.assertTrue(pair["same_environment_clean_pair"])
        self.assertFalse(pair["same_source_epoch"])
        self.assertFalse(pair["observed_memory_advantage"])

    def test_pre_main_is_incomplete_at_165_and_159(self):
        self.evidence.update(new_records=[], job_results=[], execution={})
        report = self.report()
        self.assertEqual((report["status"], report["primary_started"], report["formal_observed"]),
                         (coverage.INCOMPLETE, 165, 159))

    def test_c6_archived_matplotlib_proof_remains_required(self):
        self.evidence["previous_matplotlib_restoration_proven"] = False
        with self.assertRaises(coverage.ContractError):
            self.report()

    def test_archived_astropy_capacity_cannot_gain_a_score_or_card(self):
        self.evidence["old_records"][164]["target_pass"] = False
        with self.assertRaises(coverage.ContractError):
            self.report()

    def test_archived_nested_child_cannot_disappear(self):
        self.evidence["historical_replay"]["historical_certificates"][-1]["nested_metadata_children"] = 0
        with self.assertRaises(coverage.ContractError):
            self.report()

    def test_no_foreign_card_or_incomplete_audit(self):
        self.evidence["restored_cards_for_new_segment"] = self.contract["previous_matplotlib_restored_card_ids"]
        with self.assertRaises(coverage.ContractError):
            self.report()

    def test_new_main_cannot_precede_fresh_qualification(self):
        self.evidence["job_results"][1]["closed_verified"] = False
        with self.assertRaises(coverage.ContractError):
            self.report()


if __name__ == "__main__":
    unittest.main()
