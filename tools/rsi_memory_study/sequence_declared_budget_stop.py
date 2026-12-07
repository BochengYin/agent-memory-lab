"""Replay a future MEDIUM sequence's sealed local request/rate budget stop.

Only scoped terminal canonical evidence qualifies. Error prose, expected model
metadata, upstream 429s and incomplete cleanup never become budget proof. This
module performs no runtime construction, provider, Docker or evaluator call.
"""
from dataclasses import fields
import json
from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.models.execution import (
    AuthoritativeGatewayCloseEvidence, AgentPhaseEvidence, AgentPhaseUsageEvidence,
    AgentPhaseExitReason, AttemptGrantState,
)
from agent_memory_lab.model_gateway.attempt_grant import GatewayModelRuntimeObservationEvidence
from agent_memory_lab.model_gateway.policy import AttemptGatewayPolicy, AttemptGatewayPolicyEvidence, GatewayDenialCategory, LimitEnforcementVerdict
from agent_memory_lab.experiment_orchestrator.memory_probe_medium_sequence_limits import (
    MAX_PROVIDER_REQUESTS, SOLVER_SECONDS, CONCURRENCY, RATE_REQUESTS, RATE_WINDOW_SECONDS,
)
from tools.rsi_memory_study.sequence_audit import _canonical, _hash, _int

SCHEMA = 'rsi-memory-v1.sequence-terminal-gateway/v1'
SCOPE = 'exact_owned_terminal_diagnostic_operation; secret_free_close_and_policy_replay_only'
PHASE_FIELDS = {'attempt_id','grant_id','evidence_segment_id','grant_state','evidence_segment_sealed','environment_quiescent',
    'active_request_count_at_seal','exit_reason','resolved_agent_phase_timeout_seconds','resolved_agent_phase_close_timeout_seconds',
    'agent_started_monotonic','agent_deadline_monotonic','agent_ended_monotonic','close_started_monotonic','close_deadline_monotonic',
    'close_ended_monotonic','grant_state_transitions','transcript_segment_sealed','usage_segment_sealed','streams_drained','gateway_active_request_count_at_seal'}


def _require(value):
    if not value: raise ValueError('declared local budget stop unproven')


def _stable(value):
    return type(value) is str and 0 < len(value.encode()) <= 512 and '\0' not in value


def _close(value):
    _require(type(value) is dict and set(value) == {f.name for f in fields(AuthoritativeGatewayCloseEvidence)})
    converted = dict(value);converted['provider'] = AgentProvider(value['provider'])
    for key in ('model_grant_state_transitions','oauth_grant_state_transitions'):
        _require(type(value[key]) is list)
        converted[key] = tuple(AttemptGrantState(item) for item in value[key])
    return AuthoritativeGatewayCloseEvidence(**converted)


def _phase(value, close):
    _require(type(value) is dict and set(value) == PHASE_FIELDS)
    converted = dict(value)
    converted.update(grant_state=AttemptGrantState(value['grant_state']),exit_reason=AgentPhaseExitReason(value['exit_reason']),
        grant_state_transitions=tuple(AttemptGrantState(item) for item in value['grant_state_transitions']),
        authoritative_gateway_close=close,model_usage=AgentPhaseUsageEvidence(close.model_request_count,close.input_tokens,
            close.output_tokens,close.input_tokens+close.output_tokens,True))
    phase = AgentPhaseEvidence(**converted)
    _require(phase.exit_reason is AgentPhaseExitReason.EXCEPTION and phase.resolved_agent_phase_timeout_seconds == SOLVER_SECONDS
        and phase.resolved_agent_phase_close_timeout_seconds == 30 and _stable(phase.grant_id))
    return phase


def _pre_role_capacity_guard(receipt, envelope, phase, provider):
    """An emitted host guard proves a review call was refused before dispatch."""
    guard = receipt.get('request_budget_guard') if type(receipt) is dict else None
    keys = {'schema','status','kind','scope','workflow_id','run_id','coding_task_id','task_position',
        'outer_session_id','attempt_id','role','transport_capacity_exhausted','implementation_typed_completed','review_phase_call_count'}
    workflow = {'codex':'codex-medium-multirepo-sequence-v1','claude_code':'claude-medium-multirepo-sequence-v1'}[provider]
    if type(guard) is not dict or set(guard) != keys:
        return False
    stages = receipt.get('stages', [])
    return (guard.get('schema') == 'rsi-memory-v1.medium-sequence-request-budget-guard/v1'
        and guard.get('status') == 'observed' and guard.get('kind') == 'pre_role_capacity_exhausted'
        and guard.get('scope') == 'trusted_host_transport_capacity_before_review; no_per_role_provider_request_count_claim'
        and guard.get('workflow_id') == receipt.get('workflow',{}).get('workflow_id') == workflow
        and guard.get('run_id') == envelope['run_id'] and guard.get('coding_task_id') == envelope['coding_task_id']
        and _int(guard.get('task_position'),1,1) and _int(receipt.get('task_position'),1,1) and guard['task_position'] == receipt['task_position']
        and guard.get('outer_session_id') == envelope['agent_session_id'] and guard.get('attempt_id') == phase.attempt_id
        and guard.get('role') == 'review' and guard.get('transport_capacity_exhausted') is True
        and guard.get('implementation_typed_completed') is True and _int(guard.get('review_phase_call_count'),0,0)
        and receipt.get('completed') is False and receipt.get('failed') is True
        and _int(receipt.get('formal_phase_call_count'),1,1) and _int(receipt.get('capture',{}).get('phase_call_count'),0,0)
        and receipt.get('capture',{}).get('completed') is False
        and type(stages) is list and len(stages) == 2 and [s.get('role') for s in stages] == ['implementation','review']
        and stages[0].get('typed_completed') is True and stages[1].get('typed_completed') is False
        and _int(stages[0].get('input_pairing',{}).get('phase_call_count'),1,1)
        and _int(stages[1].get('input_pairing',{}).get('phase_call_count'),0,0)
        and stages[1].get('input_pairing',{}).get('initial_phase_request_observed') is False
        and 'native_process' not in stages[1])


def _incidental_oauth_denials(oauth):
    """Every non-2xx must be an exact local route/closed-grant denial."""
    allowed = {GatewayDenialCategory.ROUTE_NOT_DECLARED:404, GatewayDenialCategory.GRANT_NOT_ACTIVE:403}
    if (any(allowed.get(item.category) != item.response_status_code for item in oauth.denials)
        or any(value is not LimitEnforcementVerdict.WITHIN_DECLARED_POLICY for value in (
            oauth.request_limit_verdict,oauth.concurrency_limit_verdict,oauth.rate_limit_verdict))):
        return False
    denied = {}
    for item in oauth.denials:
        denied[item.response_status_code] = denied.get(item.response_status_code,0) + item.count
    return ({item.status_code:item.count for item in oauth.status_counts if not 200 <= item.status_code < 300} == denied
        and sum(denied.values()) == oauth.denied_request_count
        and sum(item.count for item in oauth.status_counts if 200 <= item.status_code < 300) == oauth.provider_request_count)


def declared_budget_stop(row, cell, telemetry, *, provider, model_id, parameters):
    """Return an unknown-quality budget classification, or an explicit refusal."""
    refused = {'gateway_budget_stop_proven':False,'budget_stop_kind':None,'budget_stop_trigger':None,
        'reason_request_limit':False,'reason_rate_limit':False}
    try:
        _require(cell.get('status') == 'infrastructure_failed' and cell.get('cleanup_proven') is telemetry.get('cleanup_proven') is True
            and cell.get('target_pass') is cell.get('regression_pass') is None
            and cell.get('memory_file') is None and ('memory_written' not in cell or cell['memory_written'] is False)
            and ('memory_admitted' not in cell or cell['memory_admitted'] is False))
        phases = telemetry.get('phases',[])
        _require(type(phases) is list and [p.get('stage') for p in phases] == ['diagnostic','close']
            and phases[0].get('result') == 'DiagnosticExecutionFailed' and phases[1].get('result') == 'LearningOperationCompleted')
        attempts = telemetry.get('attempts',[])
        _require(type(attempts) is list and len(attempts) <= 1 and all(type(item) is dict for item in attempts)
            and all(item.get(key) is None for item in attempts for key in ('evaluation_id','target_passed','regression_passed',
                'candidate_snapshot_sha256','evaluated_snapshot_sha256','evaluation_semantic_commitment'))
            and not telemetry.get('capture_card'))
        wire = phases[0].get('gateway_runtime',{});envelope = wire.get('sequence_terminal',{})
        keys = {'schema','status','scope','run_id','coding_task_id','task_position','agent_session_id','operation','phase','authoritative_close','content_sha256'}
        _require(type(envelope) is dict and set(envelope) == keys
            and len(json.dumps(envelope,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()) <= 16384
            and envelope.get('schema') == SCHEMA and envelope.get('status') == 'observed' and envelope.get('scope') == SCOPE
            and _hash(envelope.get('content_sha256')) and envelope['content_sha256'] == _canonical({k:v for k,v in envelope.items() if k!='content_sha256'}))
        _require(envelope.get('operation') == {'type':'DockerLearningDiagnosticOperation','terminal':True,'owned_active_operation':True}
            and type(envelope['operation']['terminal']) is type(envelope['operation']['owned_active_operation']) is bool
            and _stable(cell.get('run_id')) and envelope.get('run_id') == cell['run_id']
            and telemetry.get('run_id',cell['run_id']) == cell['run_id']
            and envelope.get('coding_task_id') == row['task_id'] and _int(envelope.get('task_position'),1,1)
            and _stable(telemetry.get('session_id')) and envelope.get('agent_session_id') == telemetry['session_id'])
        close = _close(envelope['authoritative_close']);phase = _phase(envelope['phase'],close)
        _require(phase.attempt_id == cell['run_id']+'-attempt-1')
        receipt = telemetry.get('agent_workflow',{}).get('observed_receipt')
        _require(type(receipt) is dict and receipt.get('completed') is not True and receipt.get('receipt_recording_failed') is not True
            and receipt.get('run_id') == cell['run_id'] and receipt.get('coding_task_id') == row['task_id']
            and receipt.get('outer_session_id') == telemetry['session_id'] and receipt.get('attempt_id') == phase.attempt_id)
        events = telemetry.get('events',[])
        _require(type(events) is list and all(type(item) is dict and item.get('run_id',cell['run_id']) == cell['run_id']
            for item in phases+events) and telemetry.get('provenance',{}).get('coding_task_id',row['task_id']) == row['task_id'])
        _require(close.provider.value == provider and close.coding_task_id == row['task_id']
            and all(item.get('attempt_id',phase.attempt_id) == phase.attempt_id for item in attempts))
        observation = GatewayModelRuntimeObservationEvidence.from_canonical_bytes(close.model_runtime_observation_canonical_json.encode())
        actual = observation.model_runtime
        _require(observation.provider.value == provider and actual.requested_model_id == actual.resolved_model_id == model_id
            and _canonical({p.name:p.value for p in actual.model_request_parameters}) == _canonical(parameters)
            and observation.inference_parameter_capture_complete is True and observation.requested_model_observed_at_gateway is True
            and observation.resolved_model_observed_at_gateway is True and observation.claude_stream_error_response_count == 0
            and 1 <= observation.inference_request_count <= MAX_PROVIDER_REQUESTS
            and wire.get('status') == 'observed' and wire.get('evidence_source') == 'stopped_active_diagnostic_phase'
            and wire.get('content_sha256') == close.model_runtime_observation_content_sha256
            and wire.get('requested_model_id') == wire.get('resolved_model_id') == model_id
            and _canonical(wire.get('parameters')) == _canonical(parameters) and wire.get('inference_parameter_capture_complete') is True
            and _int(wire.get('inference_request_count'),1,MAX_PROVIDER_REQUESTS)
            and wire['inference_request_count'] == wire.get('model_request_count') == close.model_request_count == observation.inference_request_count)
        policy = AttemptGatewayPolicy.from_canonical_bytes(close.attempt_gateway_policy_canonical_json.encode())
        evidence = AttemptGatewayPolicyEvidence.from_canonical_bytes(close.gateway_policy_evidence_canonical_json.encode(),policy=policy)
        declared = policy.model;model = evidence.model;oauth = evidence.oauth
        _require(declared.max_provider_requests_per_attempt == MAX_PROVIDER_REQUESTS and declared.max_concurrent_provider_requests == CONCURRENCY
            and declared.rate.max_provider_requests == RATE_REQUESTS and declared.rate.window_seconds == RATE_WINDOW_SECONDS
            and declared.rate.window_origin.value == 'attempt_activation')
        # Compare the persisted summary against a fresh projection of the fully
        # reconstructed terminal close; expected metadata alone proves nothing.
        from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import _observed_terminal_gateway_admission
        summary = _observed_terminal_gateway_admission(close)
        _require(summary.get('status') == 'observed' and _canonical(wire.get('gateway_admission')) == _canonical(summary))
        allowed = (GatewayDenialCategory.ATTEMPT_REQUEST_LIMIT,GatewayDenialCategory.RATE_LIMIT)
        _require(model.provider_429_response_count == oauth.provider_429_response_count == 0
            and model.requests_without_status_count == oauth.requests_without_status_count == 0
            and evidence.policy_compliant is True and _incidental_oauth_denials(oauth)
            and all(item.category in allowed and item.response_status_code == 429 for item in model.denials)
            and model.concurrency_limit_verdict is LimitEnforcementVerdict.WITHIN_DECLARED_POLICY
            and all(200 <= item.status_code < 300 or item.status_code == 429 for item in model.status_counts)
            and sum(item.count for item in model.status_counts if item.status_code == 429) == model.denied_request_count)
        request = (model.request_limit_verdict is LimitEnforcementVerdict.LIMIT_ENFORCED and model.provider_request_count == MAX_PROVIDER_REQUESTS
            and any(item.category is GatewayDenialCategory.ATTEMPT_REQUEST_LIMIT and item.count > 0 for item in model.denials))
        rate = (model.rate_limit_verdict is LimitEnforcementVerdict.LIMIT_ENFORCED and model.maximum_observed_provider_requests_in_rate_window == RATE_REQUESTS
            and any(item.category is GatewayDenialCategory.RATE_LIMIT and item.count > 0 for item in model.denials))
        guarded = (model.provider_request_count == model.received_request_count == MAX_PROVIDER_REQUESTS
            and model.denied_request_count == 0 and not model.denials
            and model.request_limit_verdict is model.rate_limit_verdict is LimitEnforcementVerdict.WITHIN_DECLARED_POLICY
            and _pre_role_capacity_guard(receipt, envelope, phase, provider))
        _require((model.denied_request_count > 0 and (request or rate)) or guarded)
        return {'gateway_budget_stop_proven':True,'budget_stop_kind':'request_limit' if request or guarded else 'rate_limit',
            'budget_stop_trigger':'pre_role_capacity_guard' if guarded else 'local_denial',
            'reason_request_limit':request or guarded,'reason_rate_limit':rate,'terminal_content_sha256':envelope['content_sha256'],
            'policy_sha256':close.attempt_gateway_policy_content_sha256,'policy_evidence_sha256':close.gateway_policy_evidence_content_sha256}
    except (ValueError,TypeError,KeyError,IndexError,AttributeError,UnicodeError,OverflowError):
        return refused


def budget_metrics(rows):
    """Budget categories stay disjoint; raw failure disposition stays available."""
    def gateway(row):
        p=row.get('sequence_audit',{})
        return p.get('proof_valid') is True and p.get('gateway_budget_stop_proven') is True and p.get('budget_stop_kind') in ('request_limit','rate_limit')
    def wall(row):
        p=row.get('sequence_audit',{})
        return p.get('proof_valid') is True and p.get('budget_stop_proven') is True and p.get('gateway_budget_stop_proven') is not True and p.get('budget_stop_kind') in (None,'wall_timeout')
    return {'solver_timeouts':sum(wall(row) for row in rows),
        'solver_no_progress_stops':sum(row.get('sequence_audit',{}).get('proof_valid') is True
            and row['sequence_audit'].get('budget_stop_proven') is True
            and row['sequence_audit'].get('budget_stop_kind')=='no_progress_timeout' for row in rows),
        'gateway_budget_stops':sum(gateway(row) for row in rows),
        'request_limit_stops':sum(gateway(row) and row['sequence_audit']['budget_stop_kind']=='request_limit' for row in rows),
        'rate_limit_stops':sum(gateway(row) and row['sequence_audit']['budget_stop_kind']=='rate_limit' for row in rows),
        'local_denial_budget_stops':sum(gateway(row) and row['sequence_audit'].get('budget_stop_trigger')=='local_denial' for row in rows),
        'pre_role_capacity_guard_stops':sum(gateway(row) and row['sequence_audit'].get('budget_stop_trigger')=='pre_role_capacity_guard' for row in rows),
        'raw_infrastructure_status_cells':sum(row.get('status')=='infrastructure_failed' for row in rows),
        'infrastructure_failures':sum(row.get('status')=='infrastructure_failed' and not gateway(row) for row in rows)}
