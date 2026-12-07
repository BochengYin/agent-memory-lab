"""Synthetic trusted inputs test policy only; these are not model or task results."""

from dataclasses import FrozenInstanceError, asdict, replace
import hashlib
import json

import pytest

from tools.rsi_memory_study import search_policy as policy


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@pytest.fixture
def plan():
    source = policy.SourcePin("source", digest("request"), digest("card"), digest("evidence"))
    return policy.SearchPlan("bounded-search", "gpt-pinned", "low", digest("profile"),
        digest("budget"), digest("renderer"), (source,), (
            policy.TaskPin("development", "development", digest("dev-projection"),
                           digest("dev-evaluation"), digest("dev-contract"), "source"),
            policy.TaskPin("retention", "retention", digest("ret-projection"),
                           digest("ret-evaluation"), digest("ret-contract"), "source")))


def proposal(variant="original-card-v1"):
    return {"schema": policy.PROPOSAL_SCHEMA, "variant_id": variant}


def raw(variant="original-card-v1"):
    return json.dumps(proposal(variant)).encode()


def usage(**changes):
    return policy.Usage(**dict({"requests": 1, "input_tokens": 20, "output_tokens": 10,
                               "elapsed_seconds": 2.0, "cost_usd": None}, **changes))


def candidate(plan, variant="original-card-v1", body="body"):
    _, record = policy.record_proposal(plan, policy.ProposalLedger(plan.sha256), raw(variant), usage())
    return policy.bind_candidate(plan, record, {row.source_id: digest(body) for row in plan.sources})


def run(completion="pass", **changes):
    return policy.RunCheck(**dict({"completion": completion, "validity": "valid", "delivery_verified": True,
                                  "cleanup_proven": True, "comparable": True}, **changes))


def comparison(plan, challenger, incumbent=None, *, development=None, retention=None):
    cases = []
    for task in plan.tasks:
        checks = ((run("fail"), run("fail"), run()) if task.role == "development"
                  else (run(), run(), run()))
        override = development if task.role == "development" else retention
        cases.append(policy.CaseComparison(task.case_id, task.evaluation_sha256, *(override or checks)))
    return policy.Comparison(plan.sha256, incumbent.sha256 if incumbent else "none", challenger.sha256, tuple(cases))


@pytest.mark.parametrize("variant", policy.VARIANT_IDS)
def test_exact_finite_proposal_schema(variant):
    from tools.rsi_memory_study.mechanisms import VARIANT_IDS
    assert policy.VARIANT_IDS == VARIANT_IDS
    document = proposal(variant)
    assert policy.parse_proposal(json.dumps(document).encode()) == document
    assert policy.validate_proposal(document) == document
    assert policy.validate_proposal(document) is not document


@pytest.mark.parametrize("document", [None, [], True, {}, {"variant_id": "original-card-v1"},
    {**proposal(), "reader_effort": "high"}, {**proposal(), "budget": 9000},
    {**proposal(), "target_spec": "private"}, {**proposal(), "schema": "other"},
    {**proposal(), "variant_id": "arbitrary-code"}, {**proposal(), "variant_id": ["original-card-v1"]}])
def test_proposal_cannot_mutate_model_budget_tasks_or_schema(document):
    with pytest.raises(policy.SearchPolicyError):
        policy.validate_proposal(document)


@pytest.mark.parametrize("value", [b"", b"not json", b"\xff", b'{}\n{}', b'{"variant_id":NaN}',
    b'{"schema":"rsi-memory-v1.proposal/v1","variant_id":"original-card-v1","variant_id":"successful-diff-v1"}',
    b" " * 4097, "not bytes"])
def test_parser_rejects_unbounded_malformed_or_ambiguous_input(value):
    with pytest.raises(policy.SearchPolicyError):
        policy.parse_proposal(value)


def test_search_plan_is_immutable_and_all_execution_pins_change_the_seal(plan):
    with pytest.raises(FrozenInstanceError):
        plan.reader_effort = "high"
    mutations = [replace(plan, reader_model="other"), replace(plan, reader_effort="high"),
        replace(plan, reader_profile_sha256=digest("other-profile")),
        replace(plan, budget_sha256=digest("other-budget")), replace(plan, renderer_sha256=digest("other-renderer")),
        replace(plan, sources=(replace(plan.sources[0], evidence_sha256=digest("other-evidence")),)),
        replace(plan, tasks=(replace(plan.tasks[0], evaluation_sha256=digest("other-eval")), plan.tasks[1]))]
    assert all(changed.sha256 != plan.sha256 for changed in mutations)
    document = plan.to_dict()
    document["reader_effort"] = "high"
    assert plan.reader_effort == "low" and plan.to_dict()["development_only"] is True


@pytest.mark.parametrize("max_proposals", [0, 3, True, 2.0])
def test_plan_caps_proposals_at_two(plan, max_proposals):
    with pytest.raises(policy.SearchPolicyError):
        replace(plan, max_proposals=max_proposals)


def test_alias_tasks_cannot_inflate_or_cross_development_retention_contracts(plan):
    with pytest.raises(policy.SearchPolicyError):
        replace(plan, tasks=(plan.tasks[0], replace(plan.tasks[1], contract_sha256=plan.tasks[0].contract_sha256)))


def test_rejected_proposal_consumes_a_slot_and_preserves_unknown_cost(plan):
    ledger = policy.ProposalLedger(plan.sha256)
    assert policy.remaining_proposals(plan, ledger) == 2
    ledger, bad = policy.record_proposal(plan, ledger, b"private-invalid-payload", usage())
    assert bad.status == "rejected" and bad.number == 1 and bad.reason_codes == ("proposal_invalid_json",)
    assert "private-invalid" not in json.dumps(asdict(bad))
    ledger, accepted = policy.record_proposal(plan, ledger, raw(), usage())
    assert accepted.status == "accepted" and policy.remaining_proposals(plan, ledger) == 0
    with pytest.raises(policy.SearchPolicyError, match="proposal_limit_reached"):
        policy.record_proposal(plan, ledger, raw("successful-diff-v1"), usage())
    costs = ledger.usage_summary()
    assert costs["requests"] == {"known_sum": 2, "missing_count": 0, "complete_sum": 2}
    assert costs["cost_usd"] == {"known_sum": 0, "missing_count": 2, "complete_sum": None}
    assert costs["input_tokens"]["complete_sum"] == 40


def test_duplicates_are_canonical_and_cost_a_slot(plan):
    ledger, first = policy.record_proposal(plan, policy.ProposalLedger(plan.sha256), raw(), usage())
    spaced = json.dumps(proposal(), indent=4).encode()
    ledger, second = policy.record_proposal(plan, ledger, spaced, usage())
    assert second.status == "duplicate" and second.reason_codes == ("duplicate_proposal",)
    assert second.proposal_sha256 == first.proposal_sha256 and second.raw_sha256 != first.raw_sha256
    assert len(ledger.records) == 2 and ledger.usage_summary()["elapsed_seconds"]["complete_sum"] == 4
    with pytest.raises(policy.SearchPolicyError):
        policy.bind_candidate(plan, second, {"source": digest("body")})


def test_failed_provider_invocation_can_be_recorded_with_unknown_usage(plan):
    unknown = policy.Usage(None, None, None, None, None)
    ledger, record = policy.record_proposer_failure(plan, policy.ProposalLedger(plan.sha256), unknown)
    assert record.status == "rejected" and len(ledger.records) == 1
    assert record.reason_codes == ("proposer_failed",) and record.raw_bytes == 0
    assert all(value["missing_count"] == 1 for value in ledger.usage_summary().values())


def test_proposer_failures_and_empty_completed_outputs_are_distinct_but_both_bounded(plan):
    ledger = policy.ProposalLedger(plan.sha256)
    original_hash = ledger.sha256
    ledger, failed = policy.record_proposer_failure(plan, ledger, usage())
    assert failed.reason_codes == ("proposer_failed",) and ledger.sha256 != original_hash
    ledger, empty = policy.record_proposal(plan, ledger, b"", usage())
    assert empty.reason_codes == ("proposal_invalid_json",)
    assert policy.remaining_proposals(plan, ledger) == 0 and ledger.usage_summary()["requests"]["complete_sum"] == 2
    with pytest.raises(policy.SearchPolicyError, match="proposal_limit_reached"):
        policy.record_proposer_failure(plan, ledger, usage())


def test_proposal_ledger_hash_includes_failed_cost_observations(plan):
    empty = policy.ProposalLedger(plan.sha256)
    left, _ = policy.record_proposer_failure(plan, empty, usage(requests=1))
    right, _ = policy.record_proposer_failure(plan, empty, usage(requests=2))
    assert left.sha256 != right.sha256


def test_oversize_completed_output_is_rejected_without_fake_raw_hash_or_prefix(plan):
    ledger, record = policy.record_oversize_proposal(plan, policy.ProposalLedger(plan.sha256), 12000, usage())
    assert record.status == "rejected" and record.reason_codes == ("proposal_too_large",)
    assert record.raw_bytes == 12000 and record.raw_sha256 is None
    assert policy.remaining_proposals(plan, ledger) == 1
    assert ledger.usage_summary()["requests"]["complete_sum"] == 1
    with pytest.raises(policy.SearchPolicyError):
        policy.record_oversize_proposal(plan, ledger, 4096, usage())


def test_changing_plan_cannot_reuse_the_ledger_or_proposal(plan):
    ledger, record = policy.record_proposal(plan, policy.ProposalLedger(plan.sha256), raw(), usage())
    changed = replace(plan, reader_effort="high")
    with pytest.raises(policy.SearchPolicyError):
        policy.remaining_proposals(changed, ledger)
    with pytest.raises(policy.SearchPolicyError):
        policy.bind_candidate(changed, record, {"source": digest("body")})


@pytest.mark.parametrize("field,value", [("requests", True), ("requests", 1.5), ("requests", -1),
    ("requests", 10 ** 400), ("elapsed_seconds", float("inf")), ("cost_usd", float("nan"))])
def test_usage_is_measured_nonnegative_or_explicitly_unknown(field, value):
    values = asdict(usage())
    values[field] = value
    with pytest.raises(policy.SearchPolicyError):
        policy.Usage(**values)


def test_candidate_hash_binds_recipe_source_body_renderer_and_plan(plan):
    baseline = candidate(plan)
    alternatives = [candidate(plan, body="different"), candidate(plan, "successful-diff-v1"),
        candidate(replace(plan, sources=(replace(plan.sources[0], memory_sha256=digest("other-card")),))),
        candidate(replace(plan, sources=(replace(plan.sources[0], evidence_sha256=digest("other-evidence")),))),
        candidate(replace(plan, renderer_sha256=digest("other-renderer"))),
        candidate(replace(plan, budget_sha256=digest("other-budget")))]
    assert all(row.sha256 != baseline.sha256 for row in alternatives)
    assert baseline.sha256 == candidate(plan).sha256


def test_candidate_requires_exact_source_body_pins(plan):
    _, record = policy.record_proposal(plan, policy.ProposalLedger(plan.sha256), raw(), usage())
    for bodies in ({}, {"other": digest("body")}, {"source": "unpinned"},
                   {"source": digest("body"), "target": digest("future")}):
        with pytest.raises(policy.SearchPolicyError):
            policy.bind_candidate(plan, record, bodies)


def test_selection_promotes_only_a_strict_development_gain_with_retention_evidence(plan):
    challenger = candidate(plan)
    decision = policy.select_candidate(plan, None, challenger, comparison(plan, challenger))
    assert decision.status == "promoted" and decision.found_improvement is True
    assert decision.selected_sha256 == challenger.sha256 and decision.development_gains == 1
    assert decision.retention_opportunities == 1 and decision.retention_losses == 0
    assert decision.retention_status == "observed_no_loss"


def test_retention_loss_rejects_a_development_gain(plan):
    challenger = candidate(plan)
    evidence = comparison(plan, challenger, retention=(run(), run(), run("fail")))
    decision = policy.select_candidate(plan, None, challenger, evidence)
    assert decision.status == "retained" and not decision.found_improvement
    assert decision.selected_sha256 == "none" and decision.retention_losses == 1
    assert decision.retention_status == "observed_loss" and "retention_loss" in decision.reason_codes


def test_development_gain_cannot_hide_a_loss_on_another_development_contract(plan):
    second = policy.TaskPin("development-second", "development", digest("second-projection"),
                            digest("second-evaluation"), digest("second-contract"), "source")
    plan = replace(plan, tasks=(*plan.tasks, second))
    incumbent, challenger = candidate(plan), candidate(plan, "successful-diff-v1")
    evidence = comparison(plan, challenger, incumbent)
    evidence = replace(evidence, cases=(*evidence.cases[:2],
        policy.CaseComparison(second.case_id, second.evaluation_sha256, run("fail"), run(), run("fail"))))
    decision = policy.select_candidate(plan, incumbent, challenger, evidence)
    assert decision.development_gains == decision.development_losses == 1
    assert decision.status == "retained" and not decision.found_improvement
    assert "development_loss" in decision.reason_codes


def test_no_retention_opportunities_are_unknown_even_with_development_gain(plan):
    challenger = candidate(plan)
    evidence = comparison(plan, challenger, retention=(run("fail"), run("fail"), run("pass")))
    decision = policy.select_candidate(plan, None, challenger, evidence)
    assert decision.status == "blocked" and decision.retention_status == "unknown"
    assert decision.retention_opportunities == 0 and not decision.found_improvement
    assert decision.reason_codes == ("zero_retention_opportunities",)


def test_plan_without_retention_cannot_promote(plan):
    plan = replace(plan, tasks=(plan.tasks[0],))
    challenger = candidate(plan)
    decision = policy.select_candidate(plan, None, challenger, comparison(plan, challenger))
    assert decision.status == "blocked" and decision.retention_status == "unknown"


def test_all_failed_development_keeps_incumbent_without_claiming_improvement(plan):
    challenger = candidate(plan)
    evidence = comparison(plan, challenger, development=(run("fail"), run("fail"), run("fail")))
    decision = policy.select_candidate(plan, None, challenger, evidence)
    assert decision.status == "retained" and decision.selected_sha256 == "none"
    assert not decision.found_improvement and "all_development_failed" in decision.reason_codes


@pytest.mark.parametrize("change,reason", [({"completion": "unknown"}, "unknown_budgeted_completion"),
    ({"validity": "infra_invalid"}, "run_validity_unproven"),
    ({"validity": "unknown"}, "run_validity_unproven"),
    ({"delivery_verified": False}, "delivery_unproven"),
    ({"cleanup_proven": False}, "cleanup_unproven"), ({"comparable": False}, "incomparable")])
@pytest.mark.parametrize("arm", [0, 1, 2])
def test_any_unproven_arm_blocks_promotion(plan, change, reason, arm):
    challenger = candidate(plan)
    checks = [run("fail"), run("fail"), run()]
    checks[arm] = replace(checks[arm], **change)
    evidence = comparison(plan, challenger, development=tuple(checks))
    decision = policy.select_candidate(plan, None, challenger, evidence)
    assert decision.status == "blocked" and reason in decision.reason_codes
    assert decision.selected_sha256 == "none" and not decision.found_improvement


def test_trusted_budget_noncompletion_is_failure_not_an_unknown_patch_score(plan):
    challenger = candidate(plan)
    evidence = comparison(plan, challenger, development=(run("fail"), run("fail"), run("fail")))
    decision = policy.select_candidate(plan, None, challenger, evidence)
    assert decision.status == "retained" and "unknown_budgeted_completion" not in decision.reason_codes


@pytest.mark.parametrize("mutation,reason", [("plan", "comparison_plan_mismatch"),
    ("candidate", "comparison_candidate_mismatch"), ("missing", "comparison_cases_mismatch"),
    ("duplicate", "comparison_cases_mismatch"), ("evaluation", "evaluation_mismatch")])
def test_selection_rejects_mixed_or_incomplete_comparison_identity(plan, mutation, reason):
    challenger = candidate(plan)
    evidence = comparison(plan, challenger)
    if mutation == "plan":
        evidence = replace(evidence, plan_sha256=digest("other-plan"))
    elif mutation == "candidate":
        evidence = replace(evidence, candidate_sha256=digest("other-body"))
    elif mutation == "missing":
        evidence = replace(evidence, cases=evidence.cases[:1])
    elif mutation == "duplicate":
        evidence = replace(evidence, cases=(evidence.cases[0], evidence.cases[0]))
    else:
        evidence = replace(evidence, cases=(replace(evidence.cases[0], evaluation_sha256=digest("other-eval")), evidence.cases[1]))
    decision = policy.select_candidate(plan, None, challenger, evidence)
    assert decision.status == "blocked" and reason in decision.reason_codes


def test_incumbent_identity_is_preserved_when_later_candidate_does_not_improve(plan):
    incumbent, challenger = candidate(plan), candidate(plan, "successful-diff-v1")
    evidence = comparison(plan, challenger, incumbent, development=(run("fail"), run(), run()))
    decision = policy.select_candidate(plan, incumbent, challenger, evidence)
    assert decision.status == "retained" and decision.selected_sha256 == incumbent.sha256
    assert decision.reason_codes == ("no_development_gain",)


def test_identical_memory_cannot_be_promoted_to_itself_from_random_outcome_variation(plan):
    incumbent = candidate(plan)
    decision = policy.select_candidate(plan, incumbent, incumbent, comparison(plan, incumbent, incumbent))
    assert decision.status == "blocked" and not decision.found_improvement
    assert "duplicate_proposal" in decision.reason_codes and decision.selected_sha256 == incumbent.sha256


def feedback():
    return {"schema": policy.FEEDBACK_SCHEMA, "rounds": [{"proposal_number": 1,
        "variant_id": "original-card-v1", "status": "retained", "reason_codes": ["no_development_gain"],
        "development": {"assigned": 1, "passed": 0, "failed": 1, "unknown": 0},
        "retention": {"opportunities": 1, "losses": 0, "unknown": 0}, "usage": asdict(usage())}]}


def test_feedback_allows_only_bounded_target_free_summaries():
    assert policy.validate_feedback({"schema": policy.FEEDBACK_SCHEMA, "rounds": []})["rounds"] == []
    document = feedback()
    validated = policy.validate_feedback(document)
    assert validated == document and validated is not document
    validated["rounds"][0]["development"]["failed"] = 9
    assert document["rounds"][0]["development"]["failed"] == 1


@pytest.mark.parametrize("mutation", ["target_spec", "raw_output", "future_path", "free_reason",
    "extra_round", "missing_round", "inconsistent_count", "bool_count", "promoted_unknown", "promoted_zero_retention"])
def test_feedback_does_not_admit_target_material_or_invented_promotion(mutation):
    document = feedback()
    row = document["rounds"][0]
    if mutation in ("target_spec", "raw_output", "future_path"):
        row[mutation] = "PRIVATE_MUST_NOT_BE_ADMITTED"
    elif mutation == "free_reason":
        row["reason_codes"] = ["private assertion text"]
    elif mutation == "extra_round":
        document["rounds"] *= 3
    elif mutation == "missing_round":
        row["proposal_number"] = 2
    elif mutation == "inconsistent_count":
        row["development"]["assigned"] = 2
    elif mutation == "bool_count":
        row["development"]["unknown"] = False
    elif mutation == "promoted_unknown":
        row["status"] = "promoted"
        row["development"] = {"assigned": 2, "passed": 1, "failed": 0, "unknown": 1}
    else:
        row["status"] = "promoted"
        row["development"] = {"assigned": 1, "passed": 1, "failed": 0, "unknown": 0}
        row["retention"]["opportunities"] = 0
    with pytest.raises(policy.SearchPolicyError):
        policy.validate_feedback(document)
