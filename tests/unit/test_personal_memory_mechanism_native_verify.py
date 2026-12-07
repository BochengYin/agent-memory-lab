import hashlib
import json
import re
import subprocess
from copy import deepcopy

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory,
    render_lessons_prompt,
)
from tools.memory_rule_search import repo_pair, repo_pair_absence
from tools.memory_rule_search.loop import digest
from tools.memory_rule_search.policy import Selection
from tools.memory_rule_search.repo_matrix import POLICIES
from tools.personal_memory.mechanism_native_verify import audit_arm

QUESTION = "Preserve the configured typed value when adding a fallback."
NAME = "agent-memory-lab-evaluator-" + "a" * 32


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def _lesson():
    return TransferableLessonMemory(
        memory_id="earlier-admitted-card",
        source_task_id="older",
        source_revision="earlier-revision",
        source_target_passed=True,
        source_regression_passed=True,
        source_outcome="first_try_success",
        invariant="Preserve the configured value when a fallback handles missing input.",
        concepts=("fallback", "value", "configured"),
        affected_surfaces=("parse_setting",),
        trigger="Adding a fallback to a typed setting.",
        verification_contexts=("Explicit zero", "Missing input"),
        change_summary="Kept original value alongside the new fallback.",
        preserve="Preserve existing value types.",
        do_not_apply_when="The documented contract retypes the value.",
    )


def _docker_absent(arguments, **_):
    assert arguments[:4] == ("docker", "container", "ls", "--all")
    assert arguments[5] == "name=^/?(" + re.escape(NAME) + ")$"
    return subprocess.CompletedProcess(arguments, 0, "", "")


def _docker_unexpected(*_, **__):
    pytest.fail("An arm without an evaluator must not query Docker")


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(repo_pair_absence, "ARTIFACT_ROOT", root)
    parent = root / "example-case"
    directory = parent / "repo" / "candidate"
    evaluation = directory / "evaluation"
    evaluation.mkdir(parents=True)
    cards = (_lesson(),)
    selection = Selection(cards, render_lessons_prompt(cards, QUESTION))
    policy = POLICIES["max1"]
    plan = {
        "model": {"model": "fake-model", "effort": "medium"},
        "policies": {"candidate": policy},
        "policy_sha256s": {"candidate": digest(policy)},
        "source_runner_pins": {"repo_checks.py": _sha("fake adapter source")},
        "evaluation_seconds": 180,
    }
    base = _sha("unmodified base")
    case = {
        "case_id": "case-one",
        "repo_id": "repo",
        "task_id": "next",
        "base_tree_sha256": base,
        "baseline_commitments": {
            "image_content_id": "sha256:" + _sha("image"),
            "repository_revision": "current-revision",
            "task_projection_sha256": _sha("task projection"),
            "supplied_candidate_sha256": base,
        },
        "exposure": {"candidate": repo_pair._packet_evidence(policy, selection, QUESTION)},
    }
    request = {
        "case_id": case["case_id"],
        "arm": "candidate",
        "base_tree_sha256": base,
        "policy_sha256": plan["policy_sha256s"]["candidate"],
        "exposure": case["exposure"]["candidate"],
    }
    _write(directory / "request.json", request)
    terminals = []
    for role in ("implementation", "review"):
        expected = request["exposure"][role]
        raw = {
            "provider": "codex", "role": role, **plan["model"], "completed": True,
            "exit_code": 0, "stop": None, "stop_cause": None, "jsonl_complete": True,
            "owned_process_group_absent": True, "stdin_submitted": True,
            "stdin_sha256": expected["stdin_sha256"], "memory_sha256": expected["sha256"],
            "credit_observation": "not_observed", "credit_terminal_error_count": 0,
            "provider_error_envelope_count": 0, "thread_sha256s": [_sha(role)],
            "events": {"error": 0, "turn.failed": 0},
            "original_stop_cause": None, "local_stop": None,
        }
        terminals.append(raw)
        _write(directory / f"{role}.json", raw)
    candidate = _sha("candidate tree")
    commitments = {**case["baseline_commitments"], "supplied_candidate_sha256": candidate}
    evaluation_request = {
        "schema": "fake-evaluator",
        "repo_id": case["repo_id"],
        "task_id": case["task_id"],
        "phase": "attempt",
        "evaluation_timeout_seconds": plan["evaluation_seconds"],
        "target_only_evidence": True,
        "commitments": commitments,
        "provider_called": False,
        "adapter_sha256": plan["source_runner_pins"]["repo_checks.py"],
    }
    checks = {
        **evaluation_request,
        "status": "completed",
        "target": False,
        "regression": None,
        "partition_statuses": {"target": "fail", "regression": "infrastructure_failure"},
        "reference_solution_loaded": False,
        "private_content_exported": False,
        "lifecycle": {"guard_assets_verified": True, "owned_cleanup_proven": True},
        "owned_evaluator_cleanup": [{"name": NAME, "container_id": _sha("new container"),
                                     "created": True, "removed": True, "network_none": True}],
    }
    _write(evaluation / "request.json", evaluation_request)
    _write(evaluation / "result.json", checks)
    result = {**request, "roles": terminals, "checks": checks, "candidate_tree_sha256": candidate}
    _write(directory / "result.json", result)
    return parent, directory, plan, case, result, selection


def _audit(fixture, *, docker_run=_docker_absent):
    parent, _, plan, case, result, selection = fixture
    return audit_arm(parent, plan, case, "candidate", result, selection, QUESTION,
                     docker_run=docker_run)


def test_scored_status_binds_actual_two_roles_and_preserves_unknown_r(fixture):
    audit = _audit(fixture)
    directory = fixture[1]
    assert (audit["status"], audit["target"], audit["regression"]) == ("scored", False, None)
    assert audit["controller_os_wait_observed"] is False
    for role, receipt in audit["roles"].items():
        assert receipt["stdin_submitted"] is True
        assert receipt["packet"]["memory_ids"] == ["earlier-admitted-card"]
        assert receipt["receipt_sha256"] == hashlib.sha256(
            (directory / f"{role}.json").read_bytes()
        ).hexdigest()
    assert audit["evaluation_receipt_sha256"] == hashlib.sha256(
        (directory / "evaluation/result.json").read_bytes()
    ).hexdigest()
    assert audit["closure_receipt_sha256"] == digest(audit["closure"])
    assert audit["cleanup_receipt_sha256"] == digest(audit["cleanup"])
    assert audit["cleanup"]["exact_evaluators"] == [NAME]


@pytest.mark.parametrize(("field", "value", "error"), [
    ("stdin_sha256", _sha("other question"), "input lineage"),
    ("memory_sha256", _sha("other bytes"), "input lineage"),
    ("stdin_submitted", False, "distinct clean native session"),
    ("owned_process_group_absent", False, "did not close"),
    ("thread_sha256s", [_sha("implementation")], "distinct clean native session"),
])
def test_even_matching_global_receipt_cannot_mask_contradictory_role(
    fixture, field, value, error
):
    _, directory, _, _, result, _ = fixture
    result["roles"][-1][field] = value
    _write(directory / "review.json", result["roles"][-1])
    _write(directory / "result.json", result)
    with pytest.raises(ValueError, match=error):
        _audit(fixture)


def test_checks_cannot_drift_from_the_base_or_their_own_partition(fixture):
    _, directory, _, _, result, _ = fixture
    checks = result["checks"]
    original = deepcopy(checks)
    checks["commitments"]["image_content_id"] = "sha256:" + _sha("other image")
    _write(directory / "evaluation/result.json", checks)
    _write(directory / "result.json", result)
    with pytest.raises(ValueError, match="commitments"):
        _audit(fixture)
    result["checks"] = original
    result["checks"]["partition_statuses"]["target"] = "pass"
    _write(directory / "evaluation/result.json", original)
    _write(directory / "result.json", result)
    with pytest.raises(ValueError, match="their own reported evaluator partition"):
        _audit(fixture)


def test_named_evaluator_must_be_independently_absent(fixture):
    def still_present(arguments, **_):
        return subprocess.CompletedProcess(arguments, 0, NAME + "\n", "")

    with pytest.raises(ValueError, match="independent exact evaluator absence"):
        _audit(fixture, docker_run=still_present)


def test_card_ids_cannot_be_attached_to_alternative_prompt_bytes(fixture):
    parent, _, plan, case, result, selection = fixture
    altered = Selection(selection.cards, "An unrecorded suggested answer.")
    with pytest.raises(ValueError, match="original admitted card rendering"):
        audit_arm(parent, plan, case, "candidate", result, altered, QUESTION,
                  docker_run=_docker_unexpected)


@pytest.mark.parametrize("status", ["budget_unknown", "credit_stop"])
def test_stops_keep_both_scores_unknown(fixture, status):
    _, directory, _, _, result, _ = fixture
    for name in ("request.json", "result.json"):
        (directory / "evaluation" / name).unlink()
    result.update(checks=None, candidate_tree_sha256=None)
    result["roles"].pop()
    (directory / "review.json").unlink()
    terminal = result["roles"][0]
    if status == "budget_unknown":
        terminal.update(completed=False, exit_code=-9, stop="deadline", stop_cause="deadline",
                        local_stop="deadline", original_stop_cause="deadline")
    else:
        terminal.update(completed=False, exit_code=1, stdin_submitted=False,
                        stop_cause="provider_credit_exhausted", credit_observation="confirmed",
                        credit_terminal_error_count=1, provider_error_envelope_count=1)
    _write(directory / "implementation.json", terminal)
    _write(directory / "result.json", result)
    receipt = _audit(fixture, docker_run=_docker_unexpected)
    assert receipt["status"] == status
    assert receipt["target"] is receipt["regression"] is receipt["evaluation_receipt_sha256"] is None
    assert receipt["credit_stop"] == (status == "credit_stop")
    if status == "credit_stop":
        assert receipt["roles"]["implementation"]["packet"] is None
