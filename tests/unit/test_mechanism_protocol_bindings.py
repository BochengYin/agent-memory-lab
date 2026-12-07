"""Pure approved-protocol and mocked native bindings; no Docker or provider."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import render_lessons_prompt
from tools.memory_rule_search import native_eval, repo_pair, repo_matrix_solvers
from tools.memory_rule_search.policy import Selection
from tools.personal_memory import mechanism_native, mechanism_native_verify
from agent_memory_lab.run_records.secret_filtering import ExactValueRunRecordSecretFilter
from tests.unit.test_personal_memory_mechanism_native_verify import _lesson
from tests.unit.test_personal_memory_mechanism_native_verify import fixture as existing_audit_fixture
from tests.unit.test_personal_memory_mechanism_native_verify import _docker_absent
from tests.unit.test_personal_memory_mechanism_native_verify import QUESTION as AUDIT_QUESTION


PROTOCOL = (
    Path(__file__).resolve().parents[2]
    / "experiment_plans/rsi-memory-v1/mechanism-protocol-20261127/candidate-protocol.txt"
).read_text(encoding="utf-8")
QUESTION = "Preserve the configured value while supplying defaults."


def _sha(value):
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


@pytest.fixture(autouse=True)
def no_external_actors(monkeypatch):
    def denied(*_args, **_kwargs):
        raise AssertionError("protocol unit tests must not create an external actor")

    monkeypatch.setattr("subprocess.Popen", denied)
    monkeypatch.setattr("socket.socket", denied)


def _bindings(protocol, root, **kwargs):
    from tools.personal_memory.mechanism_protocol_bindings import ProtocolBindings

    return ProtocolBindings(protocol, root, **kwargs)


def _selection():
    cards = (_lesson(),)
    return Selection(cards, render_lessons_prompt(cards, QUESTION))


@pytest.mark.parametrize("role", ["implementation", "review"])
@pytest.mark.parametrize("memory", ["", "Original synthetic memory bytes.\n"])
def test_empty_protocol_preserves_old_exact_prompt_and_does_not_create_evidence(tmp_path, role, memory):
    root = tmp_path / "validation"
    bound = _bindings("", root)
    assert bound.role_prompt(QUESTION, role, memory) == native_eval._role_prompt(QUESTION, role, memory)
    assert not root.exists()


@pytest.mark.parametrize("role", ["implementation", "review"])
@pytest.mark.parametrize("memory", ["", "Original synthetic memory bytes.\n"])
def test_approved_common_protocol_changes_full_stdin_for_both_roles_only(tmp_path, role, memory):
    bound = _bindings(PROTOCOL, tmp_path / "validation")
    old = native_eval._role_prompt(QUESTION, role, memory)
    new = bound.role_prompt(QUESTION, role, memory)
    assert PROTOCOL in new
    assert new.count(PROTOCOL) == 1
    assert _sha(new) != _sha(old)
    assert QUESTION in new
    if memory:
        assert memory in new


def test_protocol_cannot_silently_accept_an_unapproved_text_variant(tmp_path):
    with pytest.raises(ValueError):
        _bindings(PROTOCOL + " An unapproved extra instruction.", tmp_path / "validation")


@pytest.mark.parametrize("with_memory", [False, True])
def test_planned_packets_keep_original_memory_bytes_while_binding_new_stdin(tmp_path, with_memory):
    selection = _selection() if with_memory else Selection((), "")
    policy = mechanism_native.PACKET_POLICY
    old = repo_pair._packet_evidence(policy, selection, QUESTION)
    old_bound = _bindings("", tmp_path / "old")
    new_bound = _bindings(PROTOCOL, tmp_path / "new")
    assert old_bound.packet_evidence(policy, selection, QUESTION) == old
    new = new_bound.packet_evidence(policy, selection, QUESTION)
    for role in ("implementation", "review"):
        assert new[role]["stdin_sha256"] == _sha(new_bound.role_prompt(QUESTION, role, selection.body))
        assert new[role]["stdin_sha256"] != old[role]["stdin_sha256"]
        for key in ("sha256", "bytes", "card_sha256s", "card_source_ids"):
            assert new[role][key] == old[role][key]
        assert new[role]["sha256"] == _sha(selection.body)
    if not with_memory:
        assert new["implementation"]["bytes"] == 0
        assert new["implementation"]["card_sha256s"] == []
    assert not (tmp_path / "old").exists() and not (tmp_path / "new").exists()


def _events(*, credit=False):
    result = [
        {"type": "thread.started", "thread_id": "synthetic-thread"},
        {"type": "item.completed", "item": {
            "id": "private-reasoning", "type": "reasoning", "text": "DO_NOT_EXPORT_REASONING"
        }},
        {"type": "item.completed", "item": {
            "id": "command", "type": "command_execution", "command": "python public_check.py",
            "status": "completed", "exit_code": 0,
            "aggregated_output": "PUBLIC_CHECK_OK\n",
        }},
        {"type": "item.completed", "item": {
            "id": "earlier-message", "type": "agent_message", "text": "DO_NOT_EXPORT_EARLIER_MESSAGE"
        }},
        {"type": "item.completed", "item": {
            "id": "final-message", "type": "agent_message",
            "text": "Validation: expected preserved value; observed PUBLIC_CHECK_OK."
        }},
    ]
    result.append({"type": "turn.failed", "error": {"message": "You have run out of credits"}}
                  if credit else {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}})
    return result


@pytest.fixture
def mocked_cli(tmp_path, monkeypatch):
    from tools.personal_memory import mechanism_protocol_bindings as module

    guard = tmp_path / "shared-guard"
    guard.mkdir()
    credit_root = tmp_path / "controller"
    credit_root.mkdir()
    workspace = tmp_path / "public-workspace"
    workspace.mkdir()
    state = SimpleNamespace(calls=[], events=_events(), stderr=b"DO_NOT_EXPORT_STDERR")

    def owned_run(arguments, **kwargs):
        state.calls.append((arguments, kwargs))
        events = [dict(event) for event in state.events]
        events[0] = {"type": "thread.started", "thread_id": f"synthetic-{len(state.calls)}"}
        stdout = b"\n".join(json.dumps(event).encode() for event in events) + b"\n"
        return {"stdout": stdout, "stderr": state.stderr, "exit_code": 0, "stop": None,
                "elapsed_seconds": 0.01, "output_bytes": len(stdout) + len(state.stderr),
                "owned_process_group_absent": True, "stdin_bytes_written": len(kwargs["stdin"])}

    monkeypatch.setattr(module, "_OWNED_RUN", owned_run)
    monkeypatch.setattr(mechanism_native, "GUARD", guard)
    monkeypatch.setattr(mechanism_native, "ROOT", tmp_path)
    monkeypatch.setattr(repo_matrix_solvers, "command", lambda _provider: [sys.executable])
    return module, state, workspace, credit_root, guard


@pytest.mark.parametrize("protocol", ["", PROTOCOL], ids=["old", "approved"])
def test_actual_mocked_native_input_matches_planned_stdin_and_original_memory(mocked_cli, tmp_path, protocol):
    module, state, workspace, credit_root, _guard = mocked_cli
    evidence = tmp_path / "validation"
    bound = module.ProtocolBindings(protocol, evidence, credit_root=credit_root)
    selection = _selection()
    expected = bound.packet_evidence(mechanism_native.PACKET_POLICY, selection, QUESTION)
    for role in ("implementation", "review"):
        terminal = bound.run_role("codex", workspace, QUESTION, role, selection.body, 10)
        assert terminal["completed"] is True
        assert state.calls[-1][1]["stdin"] == bound.role_prompt(QUESTION, role, selection.body).encode()
        assert terminal["stdin_sha256"] == expected[role]["stdin_sha256"]
        assert terminal["memory_sha256"] == expected[role]["sha256"] == _sha(selection.body)
        path = evidence / f"{role}-validation.json"
        document = json.loads(path.read_text())
        assert terminal["validation_receipt_sha256"] == _sha(path.read_bytes())
        assert document["semantic_use_inferred"] is False
        assert document["final_agent_message"].startswith("Validation:")
        assert "DO_NOT_EXPORT_REASONING" not in json.dumps(document)
        assert "DO_NOT_EXPORT_EARLIER_MESSAGE" not in json.dumps(document)
        assert "DO_NOT_EXPORT_STDERR" not in json.dumps(document)
        assert path.stat().st_mode & 0o777 == 0o600


def test_validation_keeps_recent_commands_and_final_message_with_redaction(mocked_cli):
    module, _state, _workspace, _credit, _guard = mocked_cli
    secret = "SYNTHETIC_REGISTERED_VALUE_" + "x" * 3000
    events = _events()
    commands = [
        {"type": "item.completed", "item": {
            "type": "command_execution", "command": f"python public_check_{index}.py",
            "status": "completed", "exit_code": 0,
            "aggregated_output": secret + "\n" + "差" * 1000,
        }} for index in range(30)
    ]
    events[2:3] = commands
    raw = {"stdout": b"\n".join(json.dumps(event).encode() for event in events),
           "stderr": b"DO_NOT_EXPORT_STDERR"}
    document = module._validation(raw, ExactValueRunRecordSecretFilter((secret,)))
    assert document["command_count"] == 30 and len(document["commands"]) == 24
    assert document["commands"][0]["command"] == "python public_check_6.py"
    assert document["commands"][-1]["command"] == "python public_check_29.py"
    assert document["truncated"] is True
    rendered = json.dumps(document, ensure_ascii=False)
    assert "[REDACTED_SECRET]" in rendered and "SYNTHETIC_REGISTERED_VALUE_" not in rendered
    assert "DO_NOT_EXPORT_REASONING" not in rendered
    assert "DO_NOT_EXPORT_EARLIER_MESSAGE" not in rendered
    assert "DO_NOT_EXPORT_STDERR" not in rendered
    assert all(len(row["output_excerpt"].encode()) <= 1024 for row in document["commands"])


def test_sensitive_command_suppresses_its_output_in_validation(mocked_cli):
    module, *_ = mocked_cli
    events = _events()
    events[2]["item"].update(command="printenv SECRET_TOKEN", aggregated_output="DO_NOT_EXPORT_ENV_VALUE")
    document = module._validation({"stdout": b"\n".join(json.dumps(e).encode() for e in events)}, None)
    assert document["commands"][0]["command"] == "[REDACTED_SENSITIVE_COMMAND]"
    assert document["commands"][0]["output_excerpt"] is None
    assert "DO_NOT_EXPORT_ENV_VALUE" not in json.dumps(document)


def test_confirmed_credit_is_sticky_before_validation_projection_failure(mocked_cli, tmp_path, monkeypatch):
    module, state, workspace, credit, guard = mocked_cli
    state.events = _events(credit=True)

    def fail_projection(*_args):
        raise RuntimeError("synthetic projection failure")

    monkeypatch.setattr(module, "_validation", fail_projection)
    terminal = _bindings(PROTOCOL, tmp_path / "validation", credit_root=credit).run_role(
        "codex", workspace, QUESTION, "implementation", "", 10
    )
    assert terminal["credit_observation"] == "confirmed"
    assert terminal["completed"] is False
    assert (credit / "credit-stop.json").is_file() and (guard / "credit-stop.json").is_file()


def test_confirmed_credit_remains_sticky_if_terminal_parser_raises(mocked_cli, tmp_path, monkeypatch):
    module, state, workspace, credit, guard = mocked_cli
    state.events = _events(credit=True)

    def fail_terminal(_raw):
        raise RuntimeError("synthetic terminal parser failure")

    monkeypatch.setattr(repo_matrix_solvers, "_terminal", fail_terminal)
    with pytest.raises(RuntimeError, match="terminal parser failure"):
        _bindings(PROTOCOL, tmp_path / "validation", credit_root=credit).run_role(
            "codex", workspace, QUESTION, "implementation", "", 10
        )
    assert (credit / "credit-stop.json").is_file() and (guard / "credit-stop.json").is_file()


def test_model_or_command_credit_phrase_does_not_confirm_provider_credit(mocked_cli, tmp_path):
    _module, state, workspace, credit, guard = mocked_cli
    state.events[2]["item"]["aggregated_output"] = "you have run out of credits"
    terminal = _bindings(PROTOCOL, tmp_path / "validation", credit_root=credit).run_role(
        "codex", workspace, QUESTION, "implementation", "", 10
    )
    assert terminal["credit_observation"] == "not_observed"
    assert not (credit / "credit-stop.json").exists() and not (guard / "credit-stop.json").exists()


def test_frozen_arm_calls_bound_prompt_for_both_actual_mocked_roles(mocked_cli, tmp_path, monkeypatch):
    module, state, _workspace, credit, _guard = mocked_cli
    directory = tmp_path / "physical-arm"
    bound = module.ProtocolBindings(PROTOCOL, directory / "validation", credit_root=credit)
    policy = mechanism_native.PACKET_POLICY
    selection = _selection()
    base, changed = _sha("base"), _sha("changed")
    baseline = {"commitments": {"supplied_candidate_sha256": base}}
    plan = {"model": repo_matrix_solvers.MODEL_SETTINGS["codex"],
            "policies": {"candidate": policy}, "policy_sha256s": {"candidate": mechanism_native.digest(policy)},
            "source_runner_pins": {"repo_checks.py": module.ADAPTER_SHA256}, "evaluation_seconds": 180}
    case = {"case_id": "synthetic/codex/later", "repo_id": "synthetic", "task_id": "later",
            "base_tree_sha256": base,
            "exposure": {"candidate": bound.packet_evidence(policy, selection, QUESTION)}}

    def checkout(_spec, _task, workspace):
        workspace.mkdir()
        (workspace / "public.py").write_text("PUBLIC = 1\n")
        return base

    score = {"target": False, "regression": True, "adapter_sha256": module.ADAPTER_SHA256,
             "provider_called": False, "lifecycle": {"cleanup": True},
             "commitments": {"supplied_candidate_sha256": changed}}
    scoring_calls = []

    def checks(_spec, registered, _workspace, output):
        scoring_calls.append((registered, output))
        return score

    original_packet, original_checks = repo_pair._packet_evidence, repo_pair._checks
    monkeypatch.setattr(repo_pair, "_checkout", checkout)
    monkeypatch.setattr(repo_pair, "_tree", lambda *_: changed)
    monkeypatch.setattr(bound, "_checks", checks)
    result = bound.arm(plan, case, SimpleNamespace(repo_id="synthetic"), QUESTION,
                       "candidate", selection, baseline, directory)
    assert len(state.calls) == 2 and len(scoring_calls) == 1
    assert result["checks"] == score and result["candidate_tree_sha256"] == changed
    assert repo_pair._packet_evidence is original_packet and repo_pair._checks is original_checks
    for role, terminal in zip(("implementation", "review"), result["roles"], strict=True):
        assert terminal["stdin_sha256"] == case["exposure"]["candidate"][role]["stdin_sha256"]
        assert terminal["memory_sha256"] == _sha(selection.body)


@pytest.mark.parametrize("detached_receipt", [False, True])
def test_diagnostic_checks_return_only_original_score_and_validate_its_receipt(
    tmp_path, monkeypatch, detached_receipt
):
    from tools.personal_memory import mechanism_protocol_bindings as module
    from tools.memory_rule_search import repo_pair_absence

    monkeypatch.setattr(repo_pair_absence, "ARTIFACT_ROOT", tmp_path)
    monkeypatch.setattr(module.repo_matrix, "_tree", lambda *_: _sha("candidate"))
    bound = module.ProtocolBindings(PROTOCOL, tmp_path / "validation")
    score = {"target": False, "regression": True, "private_content_exported": False,
             "commitments": {"supplied_candidate_sha256": _sha("candidate")}}
    calls = []

    def diagnostics(repo_id, task, candidate, output, **kwargs):
        calls.append((repo_id, task, candidate, output, kwargs))
        output.mkdir()
        (output / "result.json").write_text(json.dumps(score))
        return {"score_receipt_sha256": _sha("detached") if detached_receipt
                else _sha((output / "result.json").read_bytes())}

    monkeypatch.setattr(module.diagnostics, "run_checks_with_diagnostics", diagnostics)
    output = tmp_path / "evaluation"
    if detached_receipt:
        with pytest.raises(ValueError, match="detached"):
            bound._checks(SimpleNamespace(repo_id="synthetic"), {"task_id": "later"}, tmp_path, output)
    else:
        assert bound._checks(SimpleNamespace(repo_id="synthetic"), {"task_id": "later"}, tmp_path, output) == score
    assert len(calls) == 1
    assert calls[0][4]["local_research_only"] is True
    assert calls[0][4]["adapter_sha256"] == module.ADAPTER_SHA256
    assert calls[0][4]["expected_candidate_sha256"] == _sha("candidate")
    assert json.loads((output / "result.json").read_text()) == score


def test_frozen_audit_accepts_new_bound_stdin_and_links_validation_and_diagnostics(existing_audit_fixture):
    from tools.personal_memory import mechanism_protocol_bindings as module

    parent, directory, plan, case, result, selection = existing_audit_fixture
    bound = module.ProtocolBindings(PROTOCOL, directory / "validation")
    plan["source_runner_pins"]["repo_checks.py"] = module.ADAPTER_SHA256
    case["exposure"]["candidate"] = bound.packet_evidence(plan["policies"]["candidate"], selection, AUDIT_QUESTION)
    result["exposure"] = case["exposure"]["candidate"]
    request = {key: result[key] for key in ("case_id", "arm", "base_tree_sha256", "policy_sha256", "exposure")}
    (directory / "request.json").write_text(json.dumps(request))
    bound.evidence_root.mkdir(mode=0o700)
    for terminal in result["roles"]:
        role = terminal["role"]
        terminal["stdin_sha256"] = case["exposure"]["candidate"][role]["stdin_sha256"]
        document = {"schema": module.VALIDATION_SCHEMA, "scope": "local_research_only", "role": role,
                    "semantic_use_inferred": False, "stdin_sha256": terminal["stdin_sha256"],
                    "memory_sha256": terminal["memory_sha256"], "status": "not_observed",
                    "command_count": 0, "truncated": False}
        path = bound.evidence_root / f"{role}-validation.json"
        module.diagnostics._write_local(path, document)
        terminal["validation_receipt_sha256"] = _sha(path.read_bytes())
        (directory / f"{role}.json").write_text(json.dumps(terminal))
    evaluation = directory / "evaluation"
    registration = json.loads((evaluation / "request.json").read_text())
    registration["adapter_sha256"] = module.ADAPTER_SHA256
    (evaluation / "request.json").write_text(json.dumps(registration))
    result["checks"]["adapter_sha256"] = module.ADAPTER_SHA256
    (evaluation / "result.json").write_text(json.dumps(result["checks"]))
    report = evaluation / "diagnostics.json"
    module.diagnostics._write_local(report, {"schema": module.diagnostics.SCHEMA, "status": "synthetic"})
    receipt = {"schema": module.diagnostics.SCHEMA, "scope": "local_research_only",
               "repo_id": case["repo_id"], "task_id": case["task_id"],
               "candidate_tree_sha256": result["candidate_tree_sha256"],
               "score_receipt_sha256": _sha((evaluation / "result.json").read_bytes()),
               "adapter_sha256": module.ADAPTER_SHA256, "diagnostics_source_sha256": module.DIAGNOSTICS_SHA256,
               "target": False, "regression": None, "diagnostics_sha256": _sha(report.read_bytes()),
               "provider_called": False, "reference_solution_loaded": False, "solver_card_optimizer_exported": False}
    module.diagnostics._write_local(evaluation / "diagnostics-receipt.json", receipt)
    (directory / "result.json").write_text(json.dumps(result))
    old_packet_function = repo_pair._packet_evidence
    audited = bound.audit_arm(parent, plan, case, "candidate", result, selection, AUDIT_QUESTION,
                              docker_run=_docker_absent)
    assert audited["target"] is False and audited["regression"] is None
    assert set(audited["validation"]) == {"implementation", "review"}
    assert audited["diagnostic_receipt_sha256"] == _sha((evaluation / "diagnostics-receipt.json").read_bytes())
    assert repo_pair._packet_evidence is old_packet_function
