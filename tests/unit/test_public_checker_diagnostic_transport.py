"""The finite local-check port stays separate from native process diagnostics."""
import json

import pytest

from agent_memory_lab.execution import public_checker_challenges as checks
from tools.rsi_memory_study.diagnostics import DiagnosticTransport


class _Port:
    model_request_limit_exhausted = False

    def __init__(self, result=None):
        self.result = result
        self.calls = []

    def execute_agent_process(self, request):
        raise AssertionError("a local batch must not be presented as a native process")

    def execute_public_checker_challenges(self, request):
        self.calls.append(request)
        return self.result


def _request():
    return checks.PublicCheckerChallengeRequest("run-1", "attempt-1", "baseline", "a" * 64)


@pytest.mark.parametrize("flags", [
    {}, {"observe_codex_items": True},
    {"observe_codex_items": True, "observe_codex_public_argument": True},
    {"observe_public_checker_challenges": True},
])
def test_existing_diagnostic_paths_do_not_gain_local_execution(tmp_path, flags):
    port = _Port()
    output = tmp_path / "diagnostics.json"
    transport = DiagnosticTransport(port, output, [], **flags)
    with pytest.raises(ValueError, match="finite typed opt-in"):
        transport.execute_public_checker_challenges(_request())
    assert port.calls == []
    assert not output.exists()


def test_opted_in_port_records_typed_batch_without_fake_native_count(tmp_path, monkeypatch):
    # Receipt validity belongs to the execution module; isolate the observer's
    # exact-type/pass-through and durable recording behavior here.
    class Result:
        def as_dict(self):
            return {"test_receipt": "already-validated-by-port"}

    monkeypatch.setattr(checks, "PublicCheckerChallengeResult", Result)
    result = Result()
    port = _Port(result)
    output = tmp_path / "diagnostics.json"
    records, batches = [], []
    transport = DiagnosticTransport(port, output, records,
        observe_codex_items=True, observe_codex_public_argument=True,
        observe_public_checker_challenges=True, public_checker_records=batches)
    request = _request()
    assert transport.execute_public_checker_challenges(request) is result
    assert port.calls == [request]
    payload = json.loads(output.read_text())
    assert records == payload["processes"] == []
    assert payload["recording_failed"] is False
    assert len(payload["public_checker_batches"]) == len(batches) == 1
    assert batches[0]["request"]["checker_sha256"] == "a" * 64
    assert batches[0]["receipt"] == result.as_dict()


def test_untyped_batch_is_not_recorded_as_success(tmp_path):
    output = tmp_path / "diagnostics.json"
    transport = DiagnosticTransport(_Port({"success": True}), output, [],
        observe_codex_items=True, observe_codex_public_argument=True,
        observe_public_checker_challenges=True)
    with pytest.raises(TypeError, match="exact typed result"):
        transport.execute_public_checker_challenges(_request())
    assert transport.public_checker_records == []
    assert not output.exists()
