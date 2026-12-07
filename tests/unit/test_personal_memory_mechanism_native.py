import hashlib
import json
import subprocess
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import TransferableLessonMemory
from tools.memory_rule_search import repo_matrix, repo_pair, repo_pair_absence
from tools.memory_rule_search.native_eval import _role_prompt
from tools.personal_memory import mechanism_native as native, mechanism_native_verify, sequence_roles


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _write(path, document):
    path.write_text(json.dumps(document) + "\n", encoding="utf-8")


def _case(index):
    repo, task = f"project-{index}", f"target-{index}"
    question = f"Preserve explicit values while merging fallback readings in {repo}."
    return {
        "meta": {
            "repo_id": repo, "task_id": task, "case_id": f"{repo}/codex/{task}",
            "repository_revision": f"current-{index}", "task_sha256": _sha(question), "position": 2,
        },
        "question": question,
        "bank": (
            TransferableLessonMemory(
                memory_id=f"admitted-{index}", source_task_id=f"earlier-{index}",
                source_revision=f"base-before-{index}", source_target_passed=True,
                source_regression_passed=True, source_outcome="first_try_success",
                invariant="Preserve reported values when only missing inputs receive a fallback.",
                concepts=("preserve", "fallback", "values"),
                affected_surfaces=("merge",),
                trigger="A caller merges defaults for unreported readings.",
                verification_contexts=("Explicit zero", "Missing input"),
                change_summary="Kept reported values when filling absent readings.",
                preserve="Preserve explicit input values.",
                do_not_apply_when="The caller explicitly requests missing-only values.",
            ),
        ),
        "provenance": {"historical_target_score_used": False, "fresh_scoring_required": True},
        "historical_target": False,
    }


def _decision(record, applicable, strict):
    result = {
        "memory_id": record.memory_id,
        "verdict": "applicable" if applicable else "not_applicable",
        "reason": "The separate review assessed the input's defaulting rule.",
        "action": "Check that explicit zero is preserved." if applicable else None,
        "evidence": [{"evidence_id": "task", "quote": "Preserve explicit values"}],
    }
    if strict:
        result["transfer"] = {
            "rule_quote": record.rule,
            "scope": {"status": "established" if applicable else "contradicted",
                      "reason": "Current task evidence confirms or contradicts the guard."},
            "exclusion": {"status": "clear", "reason": "The report is not a missing-only query."},
            "coverage": "direct" if applicable else "adjacent",
            "mechanism": "Only defaulting in the recorded missing case is supported.",
        }
    return result


def _credit(terminal):
    terminal.update(completed=False, exit_code=1, stop_cause="provider_credit_exhausted",
                    credit_observation="confirmed", credit_terminal_error_count=1,
                    provider_error_envelope_count=1)
    return terminal


@pytest.fixture
def fake_native(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    by_task = {f"target-{i}": _case(i) for i in (1, 2)}
    by_question = {case["question"]: case for case in by_task.values()}
    state = SimpleNamespace(active=False, pin="v1", credit_stage=None, change_pin=False,
                            always_abstain=False,
                            controls=[], roles=[], judges=[], scored=[], verified=[], extensions=[])
    monkeypatch.setattr(native, "ROOT", root)
    monkeypatch.setattr(native, "GUARD", root / "global-guard")
    native.GUARD.mkdir()
    monkeypatch.setattr(repo_pair_absence, "ARTIFACT_ROOT", root)
    monkeypatch.setattr(native.inventory, "load_cases", lambda: list(by_task.values()))
    monkeypatch.setattr(native, "pins", lambda: {"engine": _sha(state.pin)})
    monkeypatch.setattr(native, "AXES", native.AXES[:2])
    monkeypatch.setattr(native, "_codec", lambda: str.split)
    monkeypatch.setattr(native.signal, "signal", lambda *_: None)

    def no_real_process(*_, **__):
        pytest.fail("The native integration fixture must never create a process")

    monkeypatch.setattr(subprocess, "Popen", no_real_process)

    def new_output(path):
        path.mkdir(exist_ok=False)
        return path

    monkeypatch.setattr(repo_pair, "_new_output", new_output)

    def extension(*args):
        state.active = True
        state.extensions.append(args)

    monkeypatch.setattr(repo_matrix, "load_extension", extension)

    def case(repo, task):
        assert state.active, "the command must bind its own process-local extension"
        item = by_task[task]
        assert item["meta"]["repo_id"] == repo
        return repo, item["question"], item["meta"].copy()

    monkeypatch.setattr(native, "_case", case)

    def checkout(_spec, task, workspace):
        workspace.mkdir()
        (workspace / "task.txt").write_text(task)
        return tree(None, workspace)

    def tree(_spec, workspace):
        text = (workspace / "task.txt").read_text()
        changed = workspace / "input-state.txt"
        if changed.exists():
            text += changed.read_text()
        return _sha(text)

    def checks(repo, row, workspace, output):
        output.mkdir()
        material = workspace / "input-state.txt"
        if material.exists():
            use_cards = material.read_text() == "with-memory"
            after = row["task_id"] == "target-1"
            target = use_cards == after
            regression = (False if use_cards else True) if after else (True if use_cards else None)
            state.scored.append((row["task_id"], use_cards))
        else:
            target, regression = False, True
            state.controls.append(row["task_id"])
        request = {
            "schema": "synthetic-evaluator",
            "repo_id": repo,
            "task_id": row["task_id"],
            "phase": "attempt",
            "evaluation_timeout_seconds": native.TEST_SECONDS,
            "target_only_evidence": True,
            "commitments": {"supplied_candidate_sha256": tree(repo, workspace),
                            "image_content_id": "sha256:" + _sha("formal-image")},
            "provider_called": False,
            "adapter_sha256": repo_matrix._source_pins()["repo_checks.py"],
        }
        result = {
            **request,
            "status": "completed", "target": target, "regression": regression,
            "partition_statuses": {
                "target": "pass" if target else "fail",
                "regression": "infrastructure_failure" if regression is None else
                "pass" if regression else "fail",
            },
            "reference_solution_loaded": False, "private_content_exported": False,
            "lifecycle": {"owned_cleanup_proven": True},
            "owned_evaluator_cleanup": [{
                "name": "agent-memory-lab-evaluator-" + f"{len(state.controls)+len(state.scored):032x}",
                "container_id": _sha(str(output)), "created": True, "removed": True,
                "network_none": True,
            }],
        }
        _write(output / "request.json", request)
        _write(output / "result.json", result)
        return result

    for module in (repo_matrix, repo_pair):
        monkeypatch.setattr(module, "_checkout", checkout)
        monkeypatch.setattr(module, "_tree", tree)
        monkeypatch.setattr(module, "_checks", checks)
    monkeypatch.setattr(native.online, "_evaluator_absence",
                        lambda checks: {"status": "absent", "present_names": [], "exit_code": 0})

    def judge(request, _workspace):
        strict = request.require_transfer_contract
        state.judges.append((request.context.task_id, strict))
        terminal = {
            "completed": True, "exit_code": 0, "response_status": "json_object",
            "owned_process_group_absent": True, "stdin_submitted": True,
            "provider": "codex", "role": "applicability",
            "credit_observation": "not_observed", "stop_cause": None,
            "credit_terminal_error_count": 0, "provider_error_envelope_count": 0,
        }
        if state.credit_stage == "applicability":
            return None, _credit(terminal)
        if state.change_pin:
            state.pin = "mutated"
        applicable = not state.always_abstain and strict == (request.context.task_id == "target-1")
        return {"request_sha256": request.request_sha256,
                "decisions": [_decision(candidate.record, applicable, strict)
                              for candidate in request.candidates]}, terminal

    def role(provider, workspace, question, name, memory, seconds):
        assert state.active and 0 < seconds <= native.SOLVER_SECONDS
        task = by_question[question]["meta"]["task_id"]
        state.roles.append((task, name, bool(memory)))
        terminal = {
            **native.MODEL_SETTINGS["codex"], "provider": provider, "role": name,
            "stdin_sha256": _sha(_role_prompt(question, name, memory)), "memory_sha256": _sha(memory),
            "stdin_submitted": True, "completed": True, "owned_process_group_absent": True,
            "credit_observation": "not_observed", "stop_cause": None,
            "credit_terminal_error_count": 0, "provider_error_envelope_count": 0,
            "thread_sha256s": [_sha(str(len(state.roles)))], "exit_code": 0, "jsonl_complete": True,
        }
        if state.credit_stage == name:
            return _credit(terminal)
        (workspace / "input-state.txt").write_text("with-memory" if memory else "none")
        return terminal

    monkeypatch.setattr(sequence_roles, "judge", judge)
    monkeypatch.setattr(repo_pair, "_helper", lambda filename: (
        SimpleNamespace(run_role=role) if filename == "credit_role_v3.py"
        else SimpleNamespace(_clean_deadline=lambda _: False)
    ))

    def docker_absence(arguments, **_):
        assert arguments[:4] == ("docker", "container", "ls", "--all")
        return subprocess.CompletedProcess(arguments, 0, "", "")

    original_audit = mechanism_native_verify.audit_arm

    def verified(*args, **kwargs):
        audit = original_audit(*args, **kwargs, docker_run=docker_absence)
        state.verified.append((audit["case_id"], audit["arm"]))
        return audit

    monkeypatch.setattr(mechanism_native_verify, "audit_arm", verified)
    _write(root / "authorization.json", {"provider": "codex", "round_limit": 10})
    return root, state


def _prepare(fake_native):
    root, state = fake_native
    location = root / "preflight"
    native.prepare(location)
    state.active = False
    plan = location / "plan.json"
    return plan, hashlib.sha256(plan.read_bytes()).hexdigest()


def _close(root):
    return json.loads((root / "native" / "closed.json").read_bytes())


def _flatten_policy(policy):
    return {**policy["recall"], **{key: value for key, value in policy.items() if key != "recall"}}


def test_two_fresh_rounds_share_only_same_round_identical_packets(fake_native):
    root, state = fake_native
    path, sha = _prepare(fake_native)
    assert native.run(path, sha, root / "native") == 0
    report = _close(root)
    first, second = report["closed_rounds"]
    assert first["setting"] == "require_transfer_contract"
    assert first["adopted"] is True and second["adopted"] is False
    assert first["rule_comparison"]["decision"] == "recommend_adopt"
    assert first["rule_comparison"]["receipt_verification"] is True
    assert first["rule_comparison"]["target"]["gain"] == 2
    assert first["rule_comparison"]["regression"]["after"] == {"pass": 0, "fail": 1, "unknown": 1}
    assert first["rule_comparison"]["request"]["request_sha256"] == (
        first["rule_comparison"]["result"]["request_sha256"]
    )
    assert first["memory_vs_none"]["target"]["changed_pairs"] == 1
    assert second["rule_comparison"]["reason"] == "no_distinct_rule_packet"
    by_case = {case["case_id"]: case["logical_to_actual_run"] for case in first["results"]}
    one, two = by_case.values()
    assert one["none"] == one["incumbent"] != one["candidate"]
    assert two["none"] == two["candidate"] != two["incumbent"]
    assert len(state.controls) == len(state.extensions) == 2
    assert len(state.scored) == len(state.verified) == 6
    assert len(state.roles) == 2 * len(state.scored)
    actual_ids = [{item for row in trial["results"] for item in row.get("logical_to_actual_run", {}).values()}
                  for trial in (first, second)]
    assert actual_ids[0].isdisjoint(actual_ids[1])
    for trial in (first, second):
        old, new = map(_flatten_policy, (trial["incumbent"], trial["candidate"]))
        assert [name for name in old if old[name] != new[name]] == [trial["setting"]]


@pytest.mark.parametrize(("stage", "roles"), [
    ("applicability", 0), ("implementation", 1), ("review", 2),
])
def test_credit_forecloses_later_native_calls_and_proposals(fake_native, stage, roles):
    root, state = fake_native
    path, sha = _prepare(fake_native)
    state.credit_stage = stage
    assert native.run(path, sha, root / "native") == 1
    report = _close(root)
    assert report["status"] == "stopped_credit_exhausted"
    assert report["closed_rounds"] == []
    assert len(state.roles) == roles
    assert state.scored == []
    assert (root / "native" / "credit-stop.json").is_file()
    assert (native.GUARD / "credit-stop.json").is_file()
    if roles:
        assert len(state.verified) == 1
    assert not (root / "native" / "round-02").exists()
    prior = state.judges.copy(), state.roles.copy()
    assert native.run(path, sha, root / "blocked-native") == 1
    assert (state.judges, state.roles) == prior


@pytest.mark.parametrize("drift", ["source", "fresh_control"])
def test_plan_refuses_frozen_input_drift_before_model_work(fake_native, drift):
    root, state = fake_native
    path, sha = _prepare(fake_native)
    if drift == "source":
        state.pin = "changed-after-freeze"
        reason = "source or immutable public inputs changed"
    else:
        path.parent.joinpath("project-1-target-1", "result.json").write_text("{}")
        reason = "fresh untouched baseline evidence changed"
    with pytest.raises(ValueError, match=reason):
        native.run(path, sha, root / "native")
    assert state.judges == state.roles == []


def test_source_drift_in_assessor_stops_before_more_paid_calls(fake_native):
    root, state = fake_native
    path, sha = _prepare(fake_native)
    state.change_pin = True
    assert native.run(path, sha, root / "native") == 1
    assert len(state.judges) == 1 and state.roles == []
    assert _close(root)["closed_rounds"] == []


def test_empty_packets_require_no_solvers_and_do_not_end_proposal_search(fake_native):
    root, state = fake_native
    path, sha = _prepare(fake_native)
    state.always_abstain = True
    assert native.run(path, sha, root / "native") == 0
    report = _close(root)
    assert report["status"] == "candidate_space_exhausted"
    assert len(report["closed_rounds"]) == 2
    assert state.roles == state.scored == []
