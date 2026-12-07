from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.memory_rule_search import repo_failure_diagnostics_full as diagnostics
from tools.personal_memory import full_validation_projection as validation


def _event(kind, phase="completed", **fields):
    return {"type": f"item.{phase}", "item": {"type": kind, **fields}}


def _native(events):
    return {"stdout": "\n".join(json.dumps(event) for event in events).encode("utf-8")}


def test_role_projection_preserves_large_allowed_fields_and_all_event_phases():
    full_output = "α" * 1300
    commands = [_event("command_execution", command=f"printf {i}", aggregated_output=full_output,
                       exit_code=0, status="completed", id=f"item_{i}") for i in range(30)]
    raw = _native([
        _event("reasoning", text="PRIVATE_REASONING_SENTINEL"),
        _event("command_execution", "started", command="printf public", id="item_99"),
        *commands,
        _event("agent_message", text="first result"),
        _event("agent_message", text="second result"),
    ])
    data = validation.project_validation(raw, secret_filter=None)
    assert data["observed_event_projection_complete"] is True
    assert data["complete_underlying_shell_streams"] is False
    assert data["command_count"] == 31 and data["agent_message_count"] == 2
    assert len(data["events"]) == 33
    assert data["events"][0]["execution_scope"] == "unmediated"
    assert data["events"][1]["aggregated_output"] == full_output
    assert [row["text"] for row in data["events"][-2:]] == ["first result", "second result"]
    assert "PRIVATE_REASONING_SENTINEL" not in json.dumps(data)


def test_redaction_invalid_stream_and_projection_budget_are_explicit(monkeypatch):
    raw = _native([
        _event("command_execution", command="cat .env", aggregated_output="SENSITIVE_OUTPUT"),
        _event("agent_message", text="OPENAI_API_KEY=synthetic-redaction-value"),
    ])
    raw["stdout"] += b"\nnot an event\n"
    data = validation.project_validation(raw, secret_filter=None)
    assert data["status"] == "incomplete"
    assert "sensitive_command_and_output_suppressed" in data["incomplete_reasons"]
    assert "invalid_jsonl_event" in data["incomplete_reasons"]
    assert "SENSITIVE_OUTPUT" not in json.dumps(data)
    assert "synthetic-redaction-value" not in json.dumps(data)
    monkeypatch.setattr(validation, "MAX_PROJECTION_BYTES", 1)
    capped = validation.project_validation(raw, secret_filter=None)
    assert capped["events"] == []
    assert "projection_byte_budget_exceeded" in capped["incomplete_reasons"]
    assert capped["observed_event_projection_complete"] is False


@pytest.mark.parametrize("header,value", [
    ("Authorization: Bearer SYNTHETIC_VALUE", "SYNTHETIC_VALUE"),
    ("Proxy-Authorization: Basic synthetic-proxy-value", "synthetic-proxy-value"),
    ("Authorization: B\x1b[31mearer synthetic-ansi-value", "synthetic-ansi-value"),
])
def test_authentication_header_values_are_redacted_before_generic_matching(header, value):
    raw = _native([_event("agent_message", text=header)])
    validation_text = json.dumps(validation.project_validation(raw, secret_filter=None))
    formal_text = _pytest_report(1).replace("AssertionError: values differ", f"AssertionError: {header}")
    diagnostic_text = json.dumps(diagnostics.project_failure_diagnostics(_result(formal_text)))
    for observed in (validation_text, diagnostic_text):
        assert value not in observed
        assert "[REDACTED_SECRET]" in observed


def _result(stdout, stderr=""):
    observation = SimpleNamespace(invocation_id="synthetic", outcome=SimpleNamespace(value="FAIL"),
                                  execution_state=SimpleNamespace(value="completed"),
                                  partition=SimpleNamespace(value="target"))
    detail = SimpleNamespace(invocation_id="synthetic", stdout=stdout, stderr=stderr, process_exit_code=1)
    return SimpleNamespace(private_result=SimpleNamespace(snapshot=SimpleNamespace(observations=[observation]),
                                                        details=(detail,)))


def _pytest_report(n):
    blocks = ["================ FAILURES ================"]
    for i in range(n):
        blocks.extend([f"________ test_synthetic_{i} ________", "def PRIVATE_TEST_BODY_SENTINEL():",
                       ">       assert got == wanted", "E       AssertionError: values differ",
                       "E       Actual: observed", *["E       " + "α" * 1500 + f"-{j}" for j in range(26)],
                       "--- Captured stdout call ---", "E       PRIVATE_CAPTURED_STDOUT_SENTINEL"])
    blocks.append("=========== short test summary info ===========")
    blocks.extend(f"FAILED tests/test_secret.py::test_synthetic_{i} - AssertionError: values differ" for i in range(n))
    blocks.append("================ 11 failed ================")
    return "\n".join(blocks)


def test_formal_diagnostics_preserve_all_marked_failure_text_without_context(monkeypatch):
    report = diagnostics.project_failure_diagnostics(_result(_pytest_report(11)))
    assert report["projection_complete"] is True
    assert report["upstream_stream_integrity_proven"] is False
    failures = report["invocations"][0]["failures"]
    assert len(failures) == 11 and len(failures[-1]["error_detail_lines"]) == 28
    assert failures[-1]["error_detail_lines"][-1] == "E       " + "α" * 1500 + "-25"
    assert failures[-1]["actual"] == "observed" and failures[-1]["expected"] is None
    assert failures[-1]["expected_actual_status"] == "one_reported"
    assert not any(secret in json.dumps(report) for secret in (
        "PRIVATE_TEST_BODY_SENTINEL", "PRIVATE_CAPTURED_STDOUT_SENTINEL", "test_secret.py",
    ))
    monkeypatch.setattr(diagnostics, "MAX_STREAM_BYTES", 1)
    limited = diagnostics.project_failure_diagnostics(_result(_pytest_report(2)))
    assert limited["projection_complete"] is False
    assert "stdout_byte_budget_exceeded" in limited["incomplete_reasons"]


def test_adapter_reuses_formal_score_and_binds_new_projection_hash(monkeypatch, tmp_path):
    checks = diagnostics.legacy.repo_checks
    adapter_pin = sha256(Path(checks.__file__).read_bytes()).hexdigest()
    tree_pin = "c" * 64
    calls = []
    result = _result(_pytest_report(2))

    def synthetic_runner(repo_id, task_id, candidate, output, **settings):
        calls.append((repo_id, task_id, settings))
        _scalar_observations(result)
        score = {"adapter_sha256": adapter_pin, "commitments": {"supplied_candidate_sha256": tree_pin},
                 "provider_called": False, "reference_solution_loaded": False, "target": False, "regression": True}
        output.mkdir()
        (output / "result.json").write_text(json.dumps(score), encoding="utf-8")
        return score

    monkeypatch.setattr(checks, "run_checks", synthetic_runner)
    monkeypatch.setattr(checks, "_scalar_observations", lambda observed: [])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    output = tmp_path / "evaluation"
    with pytest.raises(ValueError, match="explicit local"):
        diagnostics.run_checks_with_diagnostics("xarray", "synthetic", candidate, output,
                                                adapter_sha256=adapter_pin, expected_candidate_sha256=tree_pin)
    assert calls == []
    receipt = diagnostics.run_checks_with_diagnostics("xarray", "synthetic", candidate, output,
                                                      adapter_sha256=adapter_pin, expected_candidate_sha256=tree_pin,
                                                      local_research_only=True)
    assert len(calls) == 1 and checks.run_checks is synthetic_runner
    assert receipt == json.loads((output / "diagnostics-receipt.json").read_bytes())
    assert receipt["schema"] == diagnostics.SCHEMA and receipt["projection_complete"] is True
    assert receipt["diagnostics_source_sha256"] == sha256(Path(diagnostics.__file__).read_bytes()).hexdigest()
    assert receipt["score_receipt_sha256"] == sha256((output / "result.json").read_bytes()).hexdigest()
    assert receipt["target"] is False and receipt["regression"] is True
    assert receipt["provider_called"] is receipt["reference_solution_loaded"] is False
    assert receipt["solver_card_optimizer_exported"] is False
