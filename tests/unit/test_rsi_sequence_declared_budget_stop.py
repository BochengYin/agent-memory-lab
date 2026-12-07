"""Future300 scoped terminal stop proofs; all objects/actors are synthetic."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest
from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.model_gateway.attempt_grant import GatewayModelRuntimeObservationEvidence,ModelResolutionObservationSource
from agent_memory_lab.model_gateway.policy import (
    AttemptGatewayPolicy,AttemptGatewayPolicyEvidence,DeclaredRouteObservation,GatewayDenialEvidence,
    GatewayDenialCategory,HttpStatusCount,BoundedLatencySummary,LimitEnforcementVerdict,
)
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from tools.rsi_memory_study import sequence_declared_budget_stop as budget
from tests.unit.test_rsi_codex_medium_sequence_runtime import terminal_context

STAGING=Path(__file__).resolve().parents[2]
assert Path(budget.__file__).is_relative_to(STAGING) and Path(runtime.__file__).is_relative_to(STAGING)
CODEX={'parallel_tool_calls':False,'reasoning_context':'all_turns','reasoning_effort':'medium','verbosity':'low'}
CLAUDE={'effort':'medium','max_tokens':32000,'thinking_type':'adaptive'}


def terminal_case(*,kind='request_limit',provider='codex',run_id='future-sequence-run',task_id='task-1',session_id=None,upstream429=False,no_denial=False,stream_error=False,request_count=None,oauth_case=None):
    count=request_count or (20 if kind=='rate_limit'else 300)
    denial=kind=='request_limit'and not no_denial
    position,operation,close,expected=terminal_context(count=count,local_denial=denial)
    phase=operation.phase_evidence
    if kind=='rate_limit'and not no_denial:
        policy=AttemptGatewayPolicy.from_canonical_bytes(close.attempt_gateway_policy_canonical_json.encode())
        evidence=AttemptGatewayPolicyEvidence.from_canonical_bytes(close.gateway_policy_evidence_canonical_json.encode(),policy=policy)
        model=replace(evidence.model,received_request_count=count+1,denied_request_count=1,
            declared_routes=(DeclaredRouteObservation(policy.model.allowed_routes[0],count+1,count,1),),
            denials=(GatewayDenialEvidence(GatewayDenialCategory.RATE_LIMIT,policy.model.allowed_routes[0],429,1),),
            status_counts=(HttpStatusCount(200,count),HttpStatusCount(429,1)),latency=BoundedLatencySummary(count+1,1,1,count+1),
            maximum_observed_provider_requests_in_rate_window=20,rate_limit_verdict=LimitEnforcementVerdict.LIMIT_ENFORCED)
        evidence=replace(evidence,model=model);raw=evidence.canonical_bytes(policy=policy).decode()
        close=replace(close,gateway_policy_evidence_canonical_json=raw,gateway_policy_evidence_content_sha256=budget._canonical(json.loads(raw)))
    if upstream429:
        policy=AttemptGatewayPolicy.from_canonical_bytes(close.attempt_gateway_policy_canonical_json.encode())
        evidence=AttemptGatewayPolicyEvidence.from_canonical_bytes(close.gateway_policy_evidence_canonical_json.encode(),policy=policy)
        model=replace(evidence.model,provider_429_response_count=1,status_counts=(HttpStatusCount(200,count-1),HttpStatusCount(429,2 if denial or kind=='rate_limit'else 1)))
        evidence=replace(evidence,model=model);raw=evidence.canonical_bytes(policy=policy).decode()
        close=replace(close,gateway_policy_evidence_canonical_json=raw,gateway_policy_evidence_content_sha256=budget._canonical(json.loads(raw)))
    if oauth_case:
        close=oauth_footprint(close,oauth_case)
    requested=AgentProvider.CLAUDE_CODE if provider=='claude_code'else AgentProvider.CODEX
    parameters=CLAUDE if provider=='claude_code'else CODEX;model_id='claude-sonnet-5'if provider=='claude_code'else'gpt-6.1-sol'
    observation=GatewayModelRuntimeObservationEvidence.from_canonical_bytes(close.model_runtime_observation_canonical_json.encode())
    observation=replace(observation,provider=requested,response_model_observed_count=count-(1 if stream_error else 0) if provider=='claude_code'else 0,
        resolution_source=ModelResolutionObservationSource.RESPONSE_ENVELOPE if provider=='claude_code'else ModelResolutionObservationSource.REQUEST_MODEL_IDENTITY,
        claude_stream_error_response_count=1 if stream_error else 0,
        model_runtime=replace(observation.model_runtime,requested_model_id=model_id,
        resolved_model_id=model_id,model_request_parameters=tuple(ModelRequestParameter(k,v)for k,v in parameters.items())))
    raw=observation.canonical_bytes.decode();model_sha=budget._canonical(json.loads(raw)['model_runtime'])
    session_id=session_id or str(uuid.uuid4());attempt_id=run_id+'-attempt-1'
    close=replace(close,provider=requested,coding_task_id=task_id,attempt_id=attempt_id,
        model_runtime_observation_canonical_json=raw,model_runtime_observation_content_sha256=budget._canonical(json.loads(raw)),model_runtime_content_sha256=model_sha)
    operation._phase_evidence=replace(phase,attempt_id=attempt_id,authoritative_gateway_close=close)
    operation._request=replace(operation._request,attempt_id=attempt_id)
    position._request=replace(position._request,run_id=run_id,coding_task_id=task_id)
    position._session=SimpleNamespace(agent_session_id=session_id)
    position._task_environment._gateway_runtime.gateway_bundle.identity=replace(position._task_environment._gateway_runtime.gateway_bundle.identity,coding_task_id=task_id,provider=requested)
    expected.update(run_id=run_id,coding_task_id=task_id,session_id=session_id,attempt_id=attempt_id)
    wire=runtime._observed_stopped_gateway_runtime(position,operation,**expected,include_sequence_terminal=True)
    assert wire.get('sequence_terminal',{}).get('status')=='observed'
    row={'task_id':task_id};cell={'run_id':run_id,'status':'infrastructure_failed','failure_reason':'diagnostic_failed',
        'target_pass':None,'regression_pass':None,'cleanup_proven':True}
    receipt={'run_id':run_id,'coding_task_id':task_id,'outer_session_id':session_id,'attempt_id':attempt_id,
        'completed':False,'failed':True,'receipt_recording_failed':False}
    telemetry={'session_id':session_id,'cleanup_proven':True,'attempts':[],'events':[],
        'provenance':{'coding_task_id':task_id},'agent_workflow':{'observed_receipt':receipt},
        'phases':[{'stage':'diagnostic','result':'DiagnosticExecutionFailed','gateway_runtime':wire},{'stage':'close','result':'LearningOperationCompleted'}]}
    if kind=='pre_role':
        workflow='codex-medium-multirepo-sequence-v1'if provider=='codex'else'claude-medium-multirepo-sequence-v1'
        receipt={'workflow':{'workflow_id':workflow},'run_id':run_id,'coding_task_id':task_id,'task_position':1,
            'outer_session_id':session_id,'attempt_id':attempt_id,'completed':False,'failed':True,'formal_phase_call_count':1,
            'capture':{'phase_call_count':0,'completed':False},'stages':[
                {'role':'implementation','typed_completed':True,'input_pairing':{'phase_call_count':1}},
                {'role':'review','typed_completed':False,'input_pairing':{'phase_call_count':0,'initial_phase_request_observed':False}}]}
        receipt['request_budget_guard']=guard_fact(receipt)
        telemetry['agent_workflow']={'observed_receipt':receipt}
    return row,cell,telemetry,{'provider':provider,'model_id':model_id,'parameters':parameters}


def oauth_footprint(close,case):
    """Real typed canonical OAuth evidence; no body, credential or provider call."""
    policy=AttemptGatewayPolicy.from_canonical_bytes(close.attempt_gateway_policy_canonical_json.encode())
    evidence=AttemptGatewayPolicyEvidence.from_canonical_bytes(close.gateway_policy_evidence_canonical_json.encode(),policy=policy)
    route=policy.oauth.allowed_routes[0];denials=[];provider_status=None;provider_count=0
    if case in ('route404','route404_provider200','route404_upstream404'):
        denials=[GatewayDenialEvidence(GatewayDenialCategory.ROUTE_NOT_DECLARED,None,404,2)]
    if case=='grant403':denials=[GatewayDenialEvidence(GatewayDenialCategory.GRANT_NOT_ACTIVE,route,403,1)]
    if case=='bad_pair':denials=[GatewayDenialEvidence(GatewayDenialCategory.ROUTE_NOT_DECLARED,None,403,2)]
    if case=='oauth_request429':
        provider_count=policy.oauth.max_provider_requests_per_attempt;provider_status=200
        denials=[GatewayDenialEvidence(GatewayDenialCategory.ATTEMPT_REQUEST_LIMIT,route,429,1)]
    elif case=='route404_provider200':provider_count=1;provider_status=200
    elif case=='route404_upstream404':provider_count=1;provider_status=404
    elif case.startswith('upstream'):provider_count=1;provider_status=int(case.removeprefix('upstream'))
    denied=sum(d.count for d in denials);total=provider_count+denied
    route_denied=sum(d.count for d in denials if d.declared_route is not None)
    statuses={}
    for d in denials:statuses[d.response_status_code]=statuses.get(d.response_status_code,0)+d.count
    if provider_count:statuses[provider_status]=statuses.get(provider_status,0)+provider_count
    routes=tuple(replace(r,received_request_count=provider_count+route_denied,provider_request_count=provider_count,
        denied_request_count=route_denied)if r.route==route else r for r in evidence.oauth.declared_routes)
    oauth=replace(evidence.oauth,declared_routes=routes,denials=tuple(denials),
        status_counts=tuple(HttpStatusCount(code,n)for code,n in sorted(statuses.items())),
        received_request_count=total,provider_request_count=provider_count,denied_request_count=denied,
        maximum_observed_concurrent_provider_requests=min(provider_count,1),
        maximum_observed_provider_requests_in_rate_window=min(provider_count,policy.oauth.rate.max_provider_requests),
        provider_429_response_count=provider_count if provider_status==429 else 0,
        latency=BoundedLatencySummary(total,1,1,total),request_limit_verdict=LimitEnforcementVerdict.LIMIT_ENFORCED if case=='oauth_request429'else LimitEnforcementVerdict.WITHIN_DECLARED_POLICY)
    raw=replace(evidence,oauth=oauth).canonical_bytes(policy=policy).decode()
    return replace(close,oauth_request_count=provider_count,gateway_policy_evidence_canonical_json=raw,
        gateway_policy_evidence_content_sha256=budget._canonical(json.loads(raw)))


def guard_fact(receipt):
    return {'schema':'rsi-memory-v1.medium-sequence-request-budget-guard/v1','status':'observed',
        'kind':'pre_role_capacity_exhausted','scope':'trusted_host_transport_capacity_before_review; no_per_role_provider_request_count_claim',
        'workflow_id':receipt['workflow']['workflow_id'],'run_id':receipt['run_id'],'coding_task_id':receipt['coding_task_id'],
        'task_position':receipt['task_position'],'outer_session_id':receipt['outer_session_id'],'attempt_id':receipt['attempt_id'],
        'role':'review','transport_capacity_exhausted':True,'implementation_typed_completed':True,'review_phase_call_count':0}


def rehash(terminal):terminal['content_sha256']=budget._canonical({k:v for k,v in terminal.items()if k!='content_sha256'})


@pytest.mark.parametrize('provider',['codex','claude_code'])
@pytest.mark.parametrize('kind',['request_limit','rate_limit','pre_role'])
def test_typed_local_limit_enforcement_allows_unknown_noformal_no_card(provider,kind):
    row,cell,t,kw=terminal_case(provider=provider,kind=kind)
    assert t['attempts']==[]
    result=budget.declared_budget_stop(row,cell,t,**kw)
    assert result['gateway_budget_stop_proven']and result['budget_stop_kind']==('request_limit'if kind=='pre_role'else kind),result
    assert result['budget_stop_trigger']==('pre_role_capacity_guard'if kind=='pre_role'else'local_denial')
    assert cell['status']=='infrastructure_failed'and cell['target_pass']is cell['regression_pass']is None and not cell.get('memory_file')


@pytest.mark.parametrize('damage',['quota_string','no_denial','upstream429','unsealed','hash','policyhash','summarycap100','foreignrun',
    'foreignsession','foreigntask','foreignattempt','notterminal','cleanup','formal','candidate','card','CandidateCompleted','privateextra','completedreceipt','oversize'])
def test_prose_partial_foreign_or_infrastructure_is_never_promoted(damage):
    row,cell,t,kw=terminal_case(no_denial=damage=='no_denial',upstream429=damage=='upstream429')
    wire=t['phases'][0]['gateway_runtime'];terminal=wire['sequence_terminal']
    if damage=='quota_string':t['diagnostic_failure_categories']=['provider_quota'];t['phases'][0]['gateway_runtime']={'status':'unavailable'}
    if damage=='unsealed':terminal['phase']['evidence_segment_sealed']=False;rehash(terminal)
    if damage=='hash':terminal['content_sha256']='0'*64
    if damage=='policyhash':terminal['authoritative_close']['attempt_gateway_policy_content_sha256']='0'*64;rehash(terminal)
    if damage=='summarycap100':wire['gateway_admission']['model']['attempt_request_limit']=100
    if damage=='foreignrun':terminal['run_id']='another-run';rehash(terminal)
    if damage=='foreignsession':terminal['agent_session_id']='another-session';rehash(terminal)
    if damage=='foreigntask':terminal['coding_task_id']='another-task';rehash(terminal)
    if damage=='foreignattempt':terminal['phase']['attempt_id']='another-attempt';rehash(terminal)
    if damage=='notterminal':terminal['operation']['terminal']=False;rehash(terminal)
    if damage=='cleanup':cell['cleanup_proven']=False
    if damage=='formal':t['phases'].insert(1,{'stage':'evaluation','result':'LearningOperationCompleted'})
    if damage=='candidate':t['attempts']=[{'candidate_snapshot_sha256':'a'*64}]
    if damage=='card':cell['memory_file']='not-earned.json'
    if damage=='CandidateCompleted':t['phases'][0]['result']='CandidateCompleted'
    if damage=='privateextra':terminal['authoritative_close']['authorization']='must-not-enter-proof';rehash(terminal)
    if damage=='completedreceipt':t['agent_workflow']={'observed_receipt':{'completed':True}}
    if damage=='oversize':terminal['scope']='x'*16385;rehash(terminal)
    result=budget.declared_budget_stop(row,cell,t,**kw)
    assert result['gateway_budget_stop_proven']is False and result['budget_stop_kind']is None,result


def test_old100_policy_export_is_unavailable_not_future300_proof():
    from tests.unit.medium_sequence_fixtures import sequence_policy_phase
    position,operation,_,expected=terminal_context(count=2,local_denial=False)
    operation._phase_evidence=sequence_policy_phase(operation.phase_evidence,cap=100)
    actual=runtime._observed_stopped_gateway_runtime(position,operation,**expected,include_sequence_terminal=True)
    assert actual.get('sequence_terminal',{}).get('status')!='observed'


def mixed_rows():
    formal={'status':'completed','target_pass':True,'regression_pass':False,'target_success':True,'joint_success':False,
        'formal_evidence_valid':True,'sequence_audit':{'proof_valid':True}}
    wall={'status':'timeout','target_pass':None,'regression_pass':None,'target_success':False,'joint_success':False,
        'formal_evidence_valid':False,'sequence_audit':{'proof_valid':True,'budget_stop_proven':True,'budget_stop_kind':'wall_timeout'}}
    request={**wall,'status':'infrastructure_failed','sequence_audit':{'proof_valid':True,'budget_stop_proven':True,'gateway_budget_stop_proven':True,'budget_stop_kind':'request_limit','budget_stop_trigger':'local_denial'}}
    rate={**request,'sequence_audit':{**request['sequence_audit'],'budget_stop_kind':'rate_limit'}}
    infrastructure={**wall,'status':'infrastructure_failed','sequence_audit':{'proof_valid':False}}
    return [formal,wall,request,rate,infrastructure]


@pytest.mark.parametrize('which',['claude_child','codex_child','claude_parent','codex_parent'])
@pytest.mark.parametrize('trigger',['local_denial','pre_role_capacity_guard'])
def test_mixed_formal_wall_request_rate_and_real_infrastructure_keep_all_denominators(which,trigger):
    from tools.rsi_memory_study import run_multirepo as claude,run_multirepo_codex as codex,run_multirepo_suite as cp,run_multirepo_codex_suite as xp
    rows=mixed_rows();rows[2]['sequence_audit']['budget_stop_trigger']=trigger;before=deepcopy(rows)
    result={'claude_child':lambda:claude.summarize(rows),'codex_child':lambda:codex.summarize(rows),
        'claude_parent':lambda:cp._metrics(rows,5),'codex_parent':lambda:xp._metrics(rows,5)}[which]()
    assert result['planned']==5 and result['target_pass']==1 and result['target_fail']==0 and result['target_unknown']==4
    assert result['formal_evaluations']==1 and result['evaluation_coverage']==.2 and result['regression_fail']==1 and result['regression_unknown']==4
    assert result['solver_timeouts']==1 and result['gateway_budget_stops']==2 and result['request_limit_stops']==result['rate_limit_stops']==1
    assert result['local_denial_budget_stops']==(2 if trigger=='local_denial'else 1)
    assert result['pre_role_capacity_guard_stops']==(1 if trigger=='pre_role_capacity_guard'else 0)
    assert result['raw_infrastructure_status_cells']==3 and result['infrastructure_failures']==1 and rows==before


def budget_fixture(f,provider,kind='request_limit',oauth_case=None):
    output,row,cell,t,selection,spec=f
    _,_,failed,kw=terminal_case(provider=provider,kind=kind,run_id=cell['run_id'],task_id=row['task_id'],session_id=t['session_id'],oauth_case=oauth_case)
    t.update(attempts=[],phases=failed['phases'],cleanup_proven=True)
    t.pop('run_id',None)
    cell.update(status='infrastructure_failed',target_pass=None,regression_pass=None,cleanup_proven=True,memory_written=False,memory_file=None,memory_admitted=False)
    t.pop('capture_card',None);t.pop('capture_candidate_unchanged',None)
    receipt=t['agent_workflow']['observed_receipt']
    receipt.update(completed=False,failed=True,attempt_id=cell['run_id']+'-attempt-1')
    receipt['stages'][1]['typed_completed']=False
    receipt['stages'][1]['native_process']={'transport_returned':True,'exit_code':1,'process_ordinal':2}
    receipt['capture'].update(phase_call_count=0,completed=False)
    t['agent_workflow']['application_status']='not_completed'
    if kind=='pre_role':
        receipt['task_position']=1
        receipt['stages'][0]['typed_completed']=True
        receipt['stages'][0]['input_pairing']['phase_call_count']=1
        receipt['stages'][1]['input_pairing'].update(phase_call_count=0,initial_phase_request_observed=False)
        receipt['stages'][1].pop('native_process',None)
        receipt['request_budget_guard']=guard_fact(receipt)
    from test_rsi_multirepo_audit import sync
    sync(f)
    return f


@pytest.mark.parametrize('provider',['claude_code','codex'])
@pytest.mark.parametrize('kind',['request_limit','rate_limit','pre_role'])
@pytest.mark.parametrize('damage',[None,'future','foreign','upstream','missingterminal','receiptcomplete','inputbody'])
def test_both_full_auditors_keep_causal_bank_and_only_accept_strong_future300_budget(tmp_path,monkeypatch,provider,kind,damage):
    if provider=='codex':
        from test_rsi_multirepo_codex_audit import fixture
        from tools.rsi_memory_study import multirepo_codex_audit as audit
    else:
        from test_rsi_multirepo_audit import fixture
        from tools.rsi_memory_study import multirepo_audit as audit
    f=budget_fixture(fixture(tmp_path,monkeypatch,memory=True),provider,kind)
    if damage=='future':f[4]['bank_before'][0]['source_position']=f[1]['position']
    if damage=='foreign':f[4]['bank_before'][0]['source_scenario_id']='foreign'
    if damage=='upstream':
        _,_,failed,_=terminal_case(provider=provider,kind=kind,run_id=f[2]['run_id'],task_id=f[1]['task_id'],session_id=f[3]['session_id'],upstream429=True)
        f[3]['phases']=failed['phases']
    if damage=='missingterminal':f[3]['phases'][0]['gateway_runtime'].pop('sequence_terminal')
    if damage=='receiptcomplete':f[3]['agent_workflow']['observed_receipt']['completed']=True
    if damage=='inputbody':f[3]['agent_workflow']['observed_receipt']['memory']['body_sha256']='f'*64
    from test_rsi_multirepo_audit import sync
    sync(f)
    result=audit.audit_cell(*f)
    assert result['proof_valid']is(damage is None),result
    assert result.get('gateway_budget_stop_proven')is(damage is None),result
    assert result['formal_evidence_valid']is False and not result['target_success']and not result['capture_admitted']
    assert result['target_pass']is result['regression_pass']is None
    if damage is None:
        assert result['budget_stop_kind']==('request_limit'if kind=='pre_role'else kind)and result['execution_completed']is False and result['mechanism_complete']is False
        assert result['quality_status']=='unevaluated_declared_budget_stop'
    assert f[2]['status']=='infrastructure_failed'


@pytest.mark.parametrize('provider',['claude_code','codex'])
@pytest.mark.parametrize('kind',['request_limit','rate_limit','pre_role'])
@pytest.mark.parametrize('valid',[True,False])
def test_actual_runner_loop_continues_only_strong_budget_stop_without_rewriting_raw_status_or_bank(tmp_path,monkeypatch,provider,kind,valid):
    from tools.rsi_memory_study import multirepo_inventory as inventory
    if provider=='codex':
        from tools.rsi_memory_study import run_multirepo_codex as run,multirepo_codex_audit as audit
        from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as flow
        from test_rsi_multirepo_codex_runner import binding
        b=binding(inventory.repo_spec('xarray'))
        monkeypatch.setattr(run,'require_binding',lambda value,spec:value)
        monkeypatch.setattr(flow,'CodexMediumSequenceWorkflowWrapper',lambda *a,**kw:SimpleNamespace())
    else:
        from tools.rsi_memory_study import run_multirepo as run,multirepo_audit as audit
    spec=inventory.repo_spec('xarray');monkeypatch.setattr(run,'ROOT',tmp_path)
    source=tmp_path/'src/frozen.py';source.parent.mkdir();source.write_text('FROZEN=True\n')
    pins={'src/frozen.py':run.file_sha(source)}
    monkeypatch.setattr(run,'source_pins',lambda:dict(pins));monkeypatch.setattr(run,'verify_repo_files',lambda spec:{'repo_spec':spec.metadata()})
    monkeypatch.setattr(run,'require_qualification',lambda *a:{'path':'new-q/audit.json','sha256':'a'*64})
    monkeypatch.setattr(run,'require_preflight',lambda *a:({'path':'new-preflight/closure.json','sha256':'b'*64},[]))
    monkeypatch.setattr(run,'public_task_text',lambda row:'Public request with no prior memory.')
    monkeypatch.setattr(run,'expected_task_semantics',lambda study,rows:{row['scenario_id']+'/'+row['task_id']:{}for row in rows})
    output=tmp_path/'new-run'
    class Study:
        def __init__(self):self.cells=[];self.calls=[];self.backend=SimpleNamespace();self.encode=lambda text:text.split()
        def freeze_stage(self,stage,rows,**kwargs):(output/stage).mkdir()
        def persist(self):(output/'cells.json').write_text(json.dumps(self.cells))
        def execute(self,stage,row,**kwargs):
            self.calls.append(row['cell_id']);run_id='fake-'+row['cell_id']
            cell={**row,'run_id':run_id,'stage':stage,'bank':kwargs['bank_facts'],'source':kwargs['source'],
                'cleanup_proven':True,'status':'completed','target_pass':True,'regression_pass':False}
            if len(self.calls)==1:
                _,failed,t,kw=terminal_case(provider=provider,kind=kind,run_id=run_id,task_id=row['task_id'])
                cell.update(failed)
                if not valid:t['cleanup_proven']=False
            else:
                t={'attempts':[],'phases':[]}
            path=output/stage/'work'/row['cell_id']/'telemetry.json';path.parent.mkdir(parents=True);path.write_text(json.dumps(t))
            self.cells.append(cell);self.persist()
            if len(self.calls)==1:raise RuntimeError('synthetic backend failure')
            return cell,None
    study=Study();monkeypatch.setattr(run,'make_study',lambda *a:(study,lambda:None))
    def cell_audit(output,row,cell,t,selection,spec):
        if cell['status']=='infrastructure_failed':
            kw={'provider':provider,'model_id':'gpt-6.1-sol'if provider=='codex'else'claude-sonnet-5','parameters':CODEX if provider=='codex'else CLAUDE}
            p=budget.declared_budget_stop(row,cell,t,**kw)
            return {**p,'proof_valid':p['gateway_budget_stop_proven'],'budget_stop_proven':p['gateway_budget_stop_proven'],
                'formal_evidence_valid':False,'target_success':False,'joint_success':False,'capture_admitted':False}
        return {'proof_valid':True,'formal_evidence_valid':True,'target_success':True,'joint_success':False,'capture_admitted':False}
    monkeypatch.setattr(audit,'audit_cell',cell_audit);monkeypatch.setattr(audit,'audit_sequence',lambda *a:{'proof_valid':True})
    monkeypatch.setattr(run,'build_report',lambda *a:{'rows':study.cells,'closed':False})
    kwargs={'image_binding':b}if provider=='codex'else{}
    if valid:
        run.run(output,spec,qualification_proof=Path('q'),environment_preflight=Path('pref'),**kwargs)
        assert len(study.calls)==4 and study.cells[0]['declared_budget_stop_continued']is True
        assert study.cells[0]['status']=='infrastructure_failed'and study.cells[0]['target_pass']is study.cells[0]['regression_pass']is None
        assert all(cell['memory_admitted']is False for cell in study.cells)
        assert json.loads((output/'bank.json').read_text())['entries']==[]
        assert json.loads((output/'sequence-closed.json').read_text())['status']=='COMPLETED'
    else:
        with pytest.raises(RuntimeError,match='synthetic backend'):run.run(output,spec,qualification_proof=Path('q'),environment_preflight=Path('pref'),**kwargs)
        assert len(study.calls)==1 and study.cells[0]['status']=='infrastructure_failed'and not (output/'sequence-closed.json').exists()
        assert not study.cells[0].get('declared_budget_stop_continued')


def test_upstream_claude_stream_error_is_real_infrastructure_even_with_local_budget_denial():
    row,cell,t,kw=terminal_case(provider='claude_code',stream_error=True)
    assert budget.declared_budget_stop(row,cell,t,**kw)['gateway_budget_stop_proven']is False


@pytest.mark.parametrize('provider',['claude_code','codex'])
@pytest.mark.parametrize('damage',['count299','quota_guard','capacity_int','review_started','review_native','implementation_incomplete','foreign_attempt','upstream429','capture_complete'])
def test_pre_role_capacity_needs_emitted_guard_exact_capacity_and_unstarted_review(provider,damage):
    row,cell,t,kw=terminal_case(provider=provider,kind='pre_role',request_count=299 if damage=='count299'else None,
        upstream429=damage=='upstream429')
    receipt=t['agent_workflow']['observed_receipt'];guard=receipt['request_budget_guard']
    if damage=='quota_guard':receipt['request_budget_guard']='quota exhausted'
    if damage=='capacity_int':guard['transport_capacity_exhausted']=1
    if damage=='review_started':receipt['stages'][1]['input_pairing']['phase_call_count']=1
    if damage=='review_native':receipt['stages'][1]['native_process']={'exit_code':0}
    if damage=='implementation_incomplete':receipt['stages'][0]['typed_completed']=False
    if damage=='foreign_attempt':guard['attempt_id']='other-attempt'
    if damage=='capture_complete':receipt['capture']['completed']=True
    result=budget.declared_budget_stop(row,cell,t,**kw)
    assert result['gateway_budget_stop_proven']is False and result['budget_stop_trigger']is None,result


@pytest.mark.parametrize('provider',['claude_code','codex'])
def test_actual_controller_guard_joins_real_typed_terminal_canonical_producer(tmp_path,monkeypatch,provider):
    from tests.unit.test_rsi_medium_sequence_request_budget_guard import fixture,BudgetTransport
    from agent_memory_lab.interfaces.coding_agent import CodingAgentError
    _,wrapper,session,phase,delegate=fixture('claude'if provider=='claude_code'else provider,tmp_path,monkeypatch)
    phase=replace(phase,attempt_id=session.start.benchmark_run_id+'-attempt-1')
    transport=BudgetTransport(delegate)
    with pytest.raises(CodingAgentError):session.run_agent_phase(phase,transport)
    actual=wrapper.metadata()['observed_receipt']
    row,cell,t,kw=terminal_case(provider=provider,kind='pre_role',run_id=actual['run_id'],
        task_id=actual['coding_task_id'],session_id=actual['outer_session_id'])
    t['agent_workflow']=wrapper.metadata()
    result=budget.declared_budget_stop(row,cell,t,**kw)
    assert result['gateway_budget_stop_proven']and result['budget_stop_kind']=='request_limit',result
    assert result['budget_stop_trigger']=='pre_role_capacity_guard'and len(transport.requests)==1
    policy=t['phases'][0]['gateway_runtime']['gateway_admission']['model']
    assert policy['denied_request_count']==0 and policy['provider_429_response_count']==0
    del t['agent_workflow']['observed_receipt']['request_budget_guard']
    assert budget.declared_budget_stop(row,cell,t,**kw)['gateway_budget_stop_proven']is False


@pytest.mark.parametrize('provider',['claude_code','codex'])
def test_typed_inactivity_stop_keeps_unknown_without_counting_as_900_wall_timeout(tmp_path,monkeypatch,provider):
    from test_rsi_multirepo_audit import stop
    if provider=='codex':
        from test_rsi_multirepo_codex_audit import fixture
        from tools.rsi_memory_study import multirepo_codex_audit as audit
    else:
        from test_rsi_multirepo_audit import fixture
        from tools.rsi_memory_study import multirepo_audit as audit
    f=fixture(tmp_path,monkeypatch,memory=True);stop(f)
    f[3]['phases'][0]['stop_evidence'].update(reason='no_progress_timeout',stopped_monotonic=801.,
        inactivity_deadline_monotonic=801.,last_trusted_progress_monotonic=1.)
    proof=audit.audit_cell(*f)
    assert proof['proof_valid']and proof['budget_stop_kind']=='no_progress_timeout',proof
    assert proof['target_pass']is proof['regression_pass']is None and not proof['formal_evidence_valid']
    metrics=budget.budget_metrics([{'status':'timeout','sequence_audit':proof}])
    assert metrics['solver_timeouts']==0 and metrics['solver_no_progress_stops']==1 and metrics['gateway_budget_stops']==0


@pytest.mark.parametrize('provider',['claude_code','codex'])
@pytest.mark.parametrize('case',['route404','grant403','route404_provider200'])
def test_incidental_oauth_local_denials_are_exactly_accounted_and_not_model_budget_cause(provider,case):
    row,cell,t,kw=terminal_case(provider=provider,oauth_case=case)
    assert 'run_id'not in t and t['events']==[]and all('run_id'not in p for p in t['phases'])
    result=budget.declared_budget_stop(row,cell,t,**kw)
    assert result['gateway_budget_stop_proven']and result['budget_stop_kind']=='request_limit',result
    assert result['budget_stop_trigger']=='local_denial'


@pytest.mark.parametrize('provider',['claude_code','codex'])
@pytest.mark.parametrize('case',['upstream401','upstream403','upstream404','upstream429','upstream500','route404_upstream404','bad_pair','oauth_request429'])
def test_oauth_unaccounted_upstream_status_wrong_local_pair_or_oauth_budget_never_proves_model_stop(provider,case):
    row,cell,t,kw=terminal_case(provider=provider,oauth_case=case)
    assert budget.declared_budget_stop(row,cell,t,**kw)['gateway_budget_stop_proven']is False


@pytest.mark.parametrize('provider',['claude_code','codex'])
@pytest.mark.parametrize('damage',['optional_root_run','optional_phase_run','optional_event_run','receipt_run','provenance_task'])
def test_real_shape_owner_joins_reject_any_present_foreign_identity(provider,damage):
    row,cell,t,kw=terminal_case(provider=provider,oauth_case='route404')
    if damage=='optional_root_run':t['run_id']='foreign'
    elif damage=='optional_phase_run':t['phases'][0]['run_id']='foreign'
    elif damage=='optional_event_run':t['events']=[{'run_id':'foreign'}]
    elif damage=='receipt_run':t['agent_workflow']['observed_receipt']['run_id']='foreign'
    else:t['provenance']['coding_task_id']='foreign'
    assert budget.declared_budget_stop(row,cell,t,**kw)['gateway_budget_stop_proven']is False


@pytest.mark.parametrize('provider',['claude_code','codex'])
def test_full_auditor_accepts_actual_no_root_run_empty_attempts_with_two_local_oauth404(tmp_path,monkeypatch,provider):
    if provider=='codex':
        from test_rsi_multirepo_codex_audit import fixture
        from tools.rsi_memory_study import multirepo_codex_audit as audit
    else:
        from test_rsi_multirepo_audit import fixture
        from tools.rsi_memory_study import multirepo_audit as audit
    f=budget_fixture(fixture(tmp_path,monkeypatch,memory=True),provider,oauth_case='route404')
    t=f[3];t['events']=[];t['provenance']['coding_task_id']=f[1]['task_id']
    assert 'run_id'not in t and t['attempts']==[]and all('run_id'not in p for p in t['phases'])
    actual=t['phases'][0]['gateway_runtime']['gateway_admission']
    assert actual['model']['provider_request_count']==300 and actual['oauth']['provider_request_count']==0
    assert actual['oauth']['denials']==[{'category':'route_not_declared','response_status_code':404,'count':2}]
    result=audit.audit_cell(*f)
    assert result['proof_valid']and result['gateway_budget_stop_proven'],result
    assert not result['formal_evidence_valid']and not result['capture_admitted']
    assert result['target_pass']is result['regression_pass']is None and f[2]['status']=='infrastructure_failed'
