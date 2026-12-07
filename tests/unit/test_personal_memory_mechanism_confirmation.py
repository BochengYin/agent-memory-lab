from copy import deepcopy
from hashlib import sha256

import pytest

from tools.personal_memory.mechanism_confirmation import decide, make_request


def _sha(value):
    return sha256(value.encode()).hexdigest()


def _packet(*cards):
    return {"memory_ids": list(cards), "content_sha256": _sha("\n".join(cards))}


def _case(name, *, before=None, after=None):
    return {
        "case_id": name,
        "context": {
            "repository": "example/project",
            "task_id": name,
            "revision": "public-base",
            "objective": "Preserve an explicit reading when applying a fallback.",
            "evidence": [],
        },
        "base_tree_sha256": _sha("public base tree"),
        "model": "example-model",
        "effort": "medium",
        "budget_seconds": 900,
        "source_bank": [
            {"memory_id": "prior-card", "content_sha256": _sha("original prior card")},
            {"memory_id": "another-card", "content_sha256": _sha("another original card")},
        ],
        "packets": {
            "before": _packet() if before is None else before,
            "after": _packet("prior-card") if after is None else after,
        },
    }


def _request(*cases):
    return make_request({"candidate_limit": 4}, {"candidate_limit": 8}, list(cases))


def _result(request, *, scores=None, regressions=None):
    runs = []
    for index, case in enumerate(request["cases"]):
        target = (False, True) if scores is None else scores[index]
        regression = (True, True) if regressions is None else regressions[index]
        for side, t, r in zip(("before", "after"), target, regression, strict=True):
            run_id = f"{case['case_id']}:{side}"
            runs.append({
                "case_id": case["case_id"],
                "side": side,
                "run_id": run_id,
                "binding_sha256": case["binding_sha256"],
                "policy_sha256": request["policy_sha256"][side],
                "closed": True,
                "owned_absence_verified": True,
                "credit_stop": False,
                "target": t,
                "regression": r,
                "closure_receipt_sha256": _sha(f"{run_id}:closure"),
                "cleanup_receipt_sha256": _sha(f"{run_id}:cleanup"),
                "evaluation_receipt_sha256": _sha(f"{run_id}:evaluation"),
                "roles": {
                    role: {
                        "packet": deepcopy(case["packets"][side]),
                        "receipt_sha256": _sha(f"{run_id}:{role}"),
                    }
                    for role in ("implementation", "review")
                },
            })
    return {"request_sha256": request["request_sha256"], "credit_stop": False, "runs": runs}


def _accept_fixture_only(request, result):
    """Unit tests simulate a trusted backend. They verify no real execution."""
    assert request["request_sha256"] == result["request_sha256"]
    return True


def test_no_default_attestation_for_reported_completed_runs():
    request = _request(_case("target"))
    result = _result(request)
    assert decide(request)["decision"] == "pending_verified_execution"
    pending = decide(request, result)
    assert pending["decision"] == "pending_verified_execution"
    assert pending["target"] is pending["regression"] is None
    assert pending["receipt_verification"] is False
    for verdict in (False, None, 1):
        refused = decide(request, result, verify_receipts=lambda *_: verdict)
        assert refused["decision"] == "inconclusive"
        assert refused["reason"] == "receipt_verification_failed"


def test_only_verified_input_changes_contribute_and_r_does_not_gate_adoption():
    request = _request(
        _case("changed"),
        _case("unchanged", before=_packet(), after=_packet()),
    )
    result = _result(request, scores=[(False, True), (True, False)],
                     regressions=[(True, False), (None, None)])
    found = decide(request, result, verify_receipts=_accept_fixture_only)
    assert found["decision"] == "recommend_adopt"
    assert found["receipt_verification"] is True
    assert found["target"] == {
        "changed_pairs": 1, "unchanged_pairs": 1, "gain": 1, "reverse": 0, "tie": 0, "unknown": 0,
    }
    assert found["regression"] == {
        "before": {"pass": 1, "fail": 0, "unknown": 1},
        "after": {"pass": 0, "fail": 1, "unknown": 1},
    }


@pytest.mark.parametrize(("scores", "decision", "reason"), [
    ([(False, True), (None, True)], "inconclusive", "unknown_target_outcome"),
    ([(False, True), (True, False)], "retain", "target_reverse"),
    ([(True, True), (False, False)], "retain", "no_target_gain"),
])
def test_target_only_recommendation(scores, decision, reason):
    request = _request(_case("one"), _case("two"))
    result = _result(request, scores=scores, regressions=[(False, True), (None, False)])
    found = decide(request, result, verify_receipts=_accept_fixture_only)
    assert (found["decision"], found["reason"]) == (decision, reason)


def test_same_packet_has_no_effect_claim_even_with_changed_scores():
    request = _request(_case("target", before=_packet("prior-card")))
    got = decide(request, _result(request), verify_receipts=_accept_fixture_only)
    assert got["decision"] == "inconclusive"
    assert got["reason"] == "no_packet_difference"
    assert got["target"]["gain"] == 0


def test_pair_binding_and_actual_role_payloads_must_match():
    request = _request(_case("target", after=_packet("prior-card", "another-card")))
    for role in ("implementation", "review"):
        result = _result(request)
        result["runs"][1]["roles"][role]["packet"] = _packet("another-card", "prior-card")
        with pytest.raises(ValueError, match="role memory packet"):
            decide(request, result, verify_receipts=_accept_fixture_only)
    for binding in ("policy_sha256", "binding_sha256"):
        result = _result(request)
        result["runs"][1][binding] = _sha("different bank or policy")
        with pytest.raises(ValueError, match="binding differs"):
            decide(request, result, verify_receipts=_accept_fixture_only)
    tampered = deepcopy(request)
    tampered["cases"][0]["budget_seconds"] += 1
    with pytest.raises(ValueError, match="SHA-256 or frozen binding"):
        decide(tampered, _result(request))
    result = _result(request)
    result["request_sha256"] = _sha("some earlier request")
    with pytest.raises(ValueError, match="different request"):
        decide(request, result)


def test_reusing_execution_or_role_receipts_fails_closed():
    request = _request(_case("target"))
    result = _result(request)
    result["runs"][1]["run_id"] = result["runs"][0]["run_id"]
    with pytest.raises(ValueError, match="distinct actual run"):
        decide(request, result)
    result = _result(request)
    result["runs"][1]["roles"]["review"]["receipt_sha256"] = (
        result["runs"][0]["roles"]["implementation"]["receipt_sha256"]
    )
    with pytest.raises(ValueError, match="receipt was reused"):
        decide(request, result, verify_receipts=_accept_fixture_only)


def test_credit_stop_and_unclosed_execution_cannot_recommend():
    request = _request(_case("one"), _case("two"))

    def verifier_must_not_be_called(*_):
        pytest.fail("A stopped or unclosed execution must never score")

    result = _result(request)
    result["runs"][2]["credit_stop"] = True
    stopped = decide(request, result, verify_receipts=verifier_must_not_be_called)
    assert stopped["reason"] == "credit_stop_reported"
    assert stopped["credit_stop_reported"] is True
    assert stopped["target"] is stopped["regression"] is None
    assert decide(request, {**result, "credit_stop": True, "runs": []})["reason"] == (
        "credit_stop_reported"
    )
    for field in ("closed", "owned_absence_verified"):
        result = _result(request)
        result["runs"][-1][field] = False
        found = decide(request, result, verify_receipts=verifier_must_not_be_called)
        assert found["reason"] == "paired_execution_incomplete"


def test_plan_binds_ordered_cards_and_rejects_unknown_banks():
    with pytest.raises(ValueError, match="distinct original cards"):
        _request(_case("target", after=_packet("unknown-card")))
    with pytest.raises(ValueError, match="packet byte hashes disagree"):
        _request(_case("target", before=_packet("prior-card"),
                       after={"memory_ids": ["prior-card"], "content_sha256": _sha("other bytes")}))
    request = _request(_case("target", before=_packet("prior-card", "another-card"),
                             after=_packet("another-card", "prior-card")))
    assert decide(request, _result(request), verify_receipts=_accept_fixture_only)["decision"] == (
        "recommend_adopt"
    )


def test_verifier_receives_snapshots_not_mutable_score_source():
    request = _request(_case("target"))
    result = _result(request)

    def verify(copy_of_request, copy_of_result):
        copy_of_request["cases"].clear()
        copy_of_result["runs"][1]["target"] = False
        result["runs"][1]["target"] = False
        return True

    assert decide(request, result, verify_receipts=verify)["decision"] == "recommend_adopt"
