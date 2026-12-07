"""Credential-free tests, including the real sidecar with a loopback TLS provider."""
import hashlib
import http.client
import json
import shutil
import subprocess
import time
from dataclasses import fields
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator import pandas_goal_gateway as goal
from agent_memory_lab.experiment_orchestrator import pandas_probe_network as network
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.production_sidecar import build_production_gateway_sidecar_program
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_production_docker_runtime import _gateway_profile


def _profile(tmp_path, provider=AgentProvider.CODEX):
    original = _gateway_profile(tmp_path, provider=provider,
                                learning_phase=LearningWorkPhase.DIAGNOSTIC)
    values = {f.name: getattr(original, f.name) for f in fields(original)
              if f.name != "profile_content_sha256"}
    values["sidecar_program"] = build_production_gateway_sidecar_program(
        node_executable=original.sidecar_program.node_executable)
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def _node(program):
    result = subprocess.run([shutil.which("node"), "-e", goal.goal_budget_javascript() + program],
                            capture_output=True, text=True, timeout=10, check=True)
    return json.loads(result.stdout)


def test_exact_120_limit_does_not_reset_between_turns_and_rejects_before_mock_forward():
    result = _node("""
let time = 0, writes = [], upstream = 0, phases = [];
const budget = createPandasGoalBudget(120, 3600000, () => time,
  evidence => writes.push(evidence), () => {}, () => {});
for (let phase = 0; phase < 6; phase++) {
  for (let index = 0; index < 21; index++) {
    if (budget.admit() === null) upstream += 1;
    time += 1;
  }
  phases.push(budget.snapshot().forwarded_model_requests);
}
process.stdout.write(JSON.stringify({upstream, phases, evidence: writes.at(-1)}));
""")
    assert result["upstream"] == 120
    assert result["phases"] == [21, 42, 63, 84, 105, 120]
    evidence = goal.validate_goal_evidence(json.dumps(result["evidence"]))
    assert evidence["rejected_requests"] == 6
    assert evidence["remaining_model_requests"] == 0
    assert evidence["request_limit_reached"] is True


def test_wall_timer_survives_idle_phase_gap_and_closes_at_deadline():
    result = _node("""
let time = 50, timer, expired = 0, evidence;
const budget = createPandasGoalBudget(120, 3600000, () => time,
  value => {evidence = value}, (callback, delay) => {timer = {callback, delay}},
  () => {expired += 1});
budget.admit();
time += 3599999;
timer.callback(); // An early timer must reschedule, not shorten the budget.
const early = {expired, delay: timer.delay};
time += 1;
timer.callback();
const rejection = budget.admit();
process.stdout.write(JSON.stringify({early, expired, rejection, evidence}));
""")
    assert result["early"] == {"expired": 0, "delay": 1}
    assert result["expired"] == 1
    assert result["rejection"] == "wall_time_limit_reached"
    evidence = goal.validate_goal_evidence(json.dumps(result["evidence"]))
    assert evidence["forwarded_model_requests"] == 1
    assert evidence["wall_time_limit_reached"] is True
    assert evidence["elapsed_model_wall_ms_at_last_write"] == 3600000


def test_synchronous_persistence_failure_prevents_forwarding():
    result = _node("""
let upstream = 0, writes = 0, failed = false;
const budget = createPandasGoalBudget(120, 3600000, () => 0, () => {
  if (++writes > 1) throw new Error('synthetic disk failure');
}, () => {}, () => {});
try {if (budget.admit() === null) upstream += 1;} catch (_) {failed = true;}
process.stdout.write(JSON.stringify({upstream, failed}));
""")
    assert result == {"upstream": 0, "failed": True}


@pytest.mark.parametrize("provider", tuple(AgentProvider))
def test_profile_hash_binds_budget_and_preserves_network_minimum_contract(tmp_path, provider):
    original = _profile(tmp_path, provider)
    result = goal.pandas_goal_runtime_profile(original)
    source = result.sidecar_program.server_source
    assert result.profile_contract_id == "pandas-offline-minimum-v1"
    assert result.attempt_gateway_policy == original.attempt_gateway_policy
    assert result.oauth_bootstrap_gateway_policy == original.oauth_bootstrap_gateway_policy
    assert result.profile_content_sha256 == result.expected_content_sha256()
    assert source.index("const pandasGoalReason") < source.index("    recordProviderAdmission(ledger, route);")
    assert source.index("const pandasNetworkReason") < source.index("const pandasGoalReason")
    assert "createPandasGoalBudget(" not in original.sidecar_program.server_source
    assert hashlib.sha256(source.encode()).hexdigest() == result.sidecar_program.server_source_sha256
    if provider is AgentProvider.CLAUDE_CODE:
        assert {p.name: p.value for p in result.model_runtime.model_request_parameters}["thinking_budget_tokens"] == 1024
    lower = goal.pandas_goal_runtime_profile(original, max_model_requests=119)
    assert lower.profile_content_sha256 != result.profile_content_sha256
    with pytest.raises(ValueError, match="already applied"):
        goal.pandas_goal_runtime_profile(result)
    completed = subprocess.run([shutil.which("node"), "--check"], input=source,
                               capture_output=True, text=True, timeout=10)
    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize("kwargs", [
    {"max_model_requests": 0}, {"max_model_requests": 301}, {"max_model_requests": True},
    {"max_model_wall_seconds": 0}, {"max_model_wall_seconds": 3601},
    {"max_model_wall_seconds": 1.0},
])
def test_policy_cannot_exceed_authorized_budget(tmp_path, kwargs):
    with pytest.raises(ValueError):
        goal.pandas_goal_runtime_profile(_profile(tmp_path), **kwargs)


def _empty_evidence():
    return _node("""
let evidence;
createPandasGoalBudget(120, 3600000, () => 0, value => {evidence = value}, () => {}, () => {});
process.stdout.write(JSON.stringify(evidence));
""")


def test_evidence_rejects_payloads_inconsistent_counts_and_unbounded_limits():
    evidence = _empty_evidence()
    assert goal.validate_goal_evidence(json.dumps(evidence)) == evidence
    for changes in ({"prompt": "secret"}, {"forwarded_model_requests": True},
                    {"remaining_model_requests": 1}, {"max_model_requests": 301},
                    {"started": True}, {"wall_time_limit_reached": True},
                    {"rejection_counts": {"arbitrary_text": 1}}):
        with pytest.raises(ValueError):
            goal.validate_goal_evidence(json.dumps({**evidence, **changes}))


def test_observer_requires_owned_gateway_and_validated_counts():
    evidence = _empty_evidence()
    calls = []
    runtime = SimpleNamespace(
        deployment=SimpleNamespace(container=SimpleNamespace(container_id="owned"),
                                   control_node_executable="node"),
        _owned_container_labels=lambda container, timeout: True,
        _command_runner=lambda argv, timeout: (calls.append(argv) or
            SimpleNamespace(returncode=0, stdout=json.dumps(evidence))),
    )
    position = SimpleNamespace(_task_environment=SimpleNamespace(_gateway_runtime=runtime))
    assert goal.observe_goal_budget(position) == {"status": "observed", **evidence}
    assert "4096" in calls[0][-1]
    runtime._owned_container_labels = lambda container, timeout: False
    assert goal.observe_goal_budget(position) == {"status": "unknown", "reason": "gateway_owner_unproven"}
    assert len(calls) == 1


def _install_local_sidecar(monkeypatch, tmp_path, *, max_requests=3, max_seconds=3600):
    from tests.integration import test_production_gateway_sidecar_contract as contract
    monkeypatch.setattr(network, "NETWORK_EVIDENCE_PATH", str(tmp_path / "network.json"))
    monkeypatch.setattr(goal, "GOAL_EVIDENCE_PATH", str(tmp_path / "goal.json"))
    profile = goal.pandas_goal_runtime_profile(_profile(tmp_path),
        max_model_requests=max_requests, max_model_wall_seconds=max_seconds)
    monkeypatch.setattr(contract, "PRODUCTION_GATEWAY_SIDECAR_SOURCE", profile.sidecar_program.server_source)
    monkeypatch.setattr(contract, "PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256", profile.sidecar_program.server_source_sha256)
    return contract


def test_real_node_sidecar_cumulative_limit_survives_sealed_phase_transitions(tmp_path, monkeypatch):
    contract = _install_local_sidecar(monkeypatch, tmp_path)
    with (contract._running_tls_provider(tmp_path) as (port, upstream),
          contract._running_sidecar(upstream_port=port)):
        runtime = contract._runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="goal-local-bootstrap")
        assert runtime.close_oauth_bootstrap().oauth_provider_request_count == 0
        phase_counts = []
        for phase in range(3):
            grant = f"goal-grant-{phase}"
            contract._activate(runtime, attempt_id=f"goal-attempt-{phase}", grant_id=grant,
                policy=contract._attempt_policy_with_limits(policy_id=f"goal-policy-{phase}",
                    model_requests=10, model_concurrency=2, model_rate=10))
            statuses = [contract._send_model_request(contract._codex_request_body())[0]
                        for _ in range(2)]
            assert statuses == ([200, 200] if phase == 0 else [200, 403] if phase == 1 else [403, 403])
            closed = contract._close(runtime, grant, late=False)
            seal = closed.grant_evidence.gateway_usage_seal
            assert seal.attempt_gateway_policy_evidence.policy_compliant is True
            phase_counts.append(seal.model_provider_request_count)
        assert phase_counts == [2, 1, 0]
        assert len(upstream.requests) == 3
        evidence = goal.validate_goal_evidence((tmp_path / "goal.json").read_text())
        assert evidence["forwarded_model_requests"] == 3
        assert evidence["rejected_requests"] == 3
        assert evidence["request_limit_reached"] is True


def test_real_node_wall_limit_remains_expired_in_new_phase(tmp_path, monkeypatch):
    contract = _install_local_sidecar(monkeypatch, tmp_path, max_requests=120, max_seconds=1)
    with (contract._running_tls_provider(tmp_path) as (port, upstream),
          contract._running_sidecar(upstream_port=port)):
        runtime = contract._runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="goal-local-bootstrap")
        runtime.close_oauth_bootstrap()
        policy = contract._attempt_policy_with_limits(policy_id="goal-wall-policy")
        contract._activate(runtime, attempt_id="goal-wall-first", grant_id="goal-wall-first", policy=policy)
        assert contract._send_model_request(contract._codex_request_body())[0] == 200
        contract._close(runtime, "goal-wall-first", late=False)
        time.sleep(1.05)
        contract._activate(runtime, attempt_id="goal-wall-second", grant_id="goal-wall-second", policy=policy)
        assert contract._send_model_request(contract._codex_request_body())[0] == 403
        closed = contract._close(runtime, "goal-wall-second", late=False)
        assert closed.grant_evidence.gateway_usage_seal.model_provider_request_count == 0
        assert len(upstream.requests) == 1
        evidence = goal.validate_goal_evidence((tmp_path / "goal.json").read_text())
        assert evidence["wall_time_limit_reached"] is True
        assert evidence["rejection_counts"]["wall_time_limit_reached"] == 1


def test_real_node_wall_deadline_aborts_a_pending_provider_response(tmp_path, monkeypatch):
    contract = _install_local_sidecar(monkeypatch, tmp_path, max_requests=120, max_seconds=1)
    with (contract._running_tls_provider(tmp_path) as (port, upstream),
          contract._running_sidecar(upstream_port=port)):
        runtime = contract._runtime()
        runtime.open_oauth_bootstrap(bootstrap_id="goal-local-bootstrap")
        runtime.close_oauth_bootstrap()
        contract._activate(runtime, attempt_id="goal-wall-pending", grant_id="goal-wall-pending",
                           policy=contract._attempt_policy())
        started = time.monotonic()
        with pytest.raises((http.client.RemoteDisconnected, ConnectionResetError)):
            contract._send_model_request(contract._codex_request_body(),
                extra_headers={"x-aml-synthetic-delay": "1"})
        assert time.monotonic() - started < 2.5
        assert upstream.delayed_request_started.is_set()
        evidence = goal.validate_goal_evidence((tmp_path / "goal.json").read_text())
        assert evidence["wall_time_limit_reached"] is True
        assert evidence["forwarded_model_requests"] == 1
        assert contract._send_model_request(contract._codex_request_body())[0] == 403
        assert len(upstream.requests) == 1


def test_exact_300_limit_across_six_phases():
    result = _node('''
let evidence, forwarded = 0, phases = [];
const budget = createPandasGoalBudget(300, 3600000, () => 0,
  value => {evidence = value}, () => {}, () => {});
for (let phase = 0; phase < 6; phase++) {
  for (let i = 0; i < 51; i++) if (budget.admit() === null) forwarded++;
  phases.push(forwarded);
}
process.stdout.write(JSON.stringify({forwarded, phases, evidence}));
''')
    assert result['forwarded'] == 300
    assert result['phases'] == [51, 102, 153, 204, 255, 300]
    evidence = goal.validate_goal_evidence(json.dumps(result['evidence']))
    assert evidence['rejected_requests'] == 6
    assert evidence['remaining_model_requests'] == 0
