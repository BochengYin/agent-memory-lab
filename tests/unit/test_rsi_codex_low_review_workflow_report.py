"""PRIVATE UNEXECUTED TEST DRAFT: real Codex driver + fake transport; no provider."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (AgentPhaseRequest, AgentProcessResult,
    FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest)
from agent_memory_lab.models.policies import AttemptPolicy
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_low_review_workflow as flow
from tools.rsi_memory_study import codex_low_review_workflow_report as proof
from tools.rsi_memory_study.diagnostics import DiagnosticAgent
from tools.rsi_memory_study import codex01591_image as image
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_low as binding

REPO = Path(__file__).resolve().parents[2]


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2).encode()+b'\n')
    return proof._sha(path.read_bytes())


class _Transport(AgentProcessTransport):
    @property
    def model_request_limit_exhausted(self): return False

    def execute_agent_process(self, request):
        self.calls = getattr(self,'calls',0)+1
        events = [{'type':'thread.started','thread_id':'synthetic-thread-'+str(self.calls)},
            {'type':'item.completed','item':{'type':'agent_message','text':'Synthetic local result'}},
            {'type':'turn.completed','usage':{'input_tokens':4,'cached_input_tokens':0,'output_tokens':2}}]
        return AgentProcessResult(0, ''.join(json.dumps(e)+'\n' for e in events), '')


def _fixture(tmp_path, *, original=False, quality=True):
    repo = tmp_path / 'repository';root=repo/'artifacts/rsi-memory-v1';directory=root/'study';stage='stage-review'
    scenario,task=('swe-context-sympy-10','rel-19484') if original else ('memory-probe-synthetic-v2','numeric-related-v1')
    row={'cell_id':'cell','role':'target' if original else 'calibration','arm':'none','scenario_id':scenario,'task_id':task,'repetition':1}
    public='Public request café 中文. Preserve final character.'
    public_path=repo/'benchmarks/coding_agent_memory_continuity/repository_scenarios'/scenario/'public/coding_tasks'/(task+'.md')
    public_path.parent.mkdir(parents=True);public_path.write_text(public)
    lock={'schema':image.SCHEMA,'image_content_id':flow.IMAGE_ID,'image_reference':'agent-memory-lab-codex01591-probe-solver@'+flow.IMAGE_ID,
        'platform':'linux/arm64','parent_solver_image_content_id':image.PARENT_ID,'parent_solver_lock_sha256':image.PARENT_LOCK_SHA256,
        'public_package_metadata':dict(image.METADATA),'artifact_file_manifest_sha256':'9'*64,'build_context_sha256':'8'*64,'image_admission_manifest_sha256':'7'*64}
    lockref={'path':'solver-lock.json','sha256':_write(repo/'solver-lock.json',lock)}
    request={'stage':stage,'profile_id':flow.PROFILE_ID,'agent_workflow':flow.workflow_selection(),
        'native_client':binding.CLIENT_ID,'native_client_solver_lock':lockref,
        'source_seconds':900,'reader_seconds':900,'idle_seconds':800,'evaluation_seconds':120,'source_attempts':2,'cells':[row]}
    budget={'source_seconds':900,'reader_seconds':900,'diagnostic_no_progress_seconds':800,'evaluation_seconds':120,
        'source_max_attempts':2,'target_max_attempts':1,'attempt_policy':{'model':{'max_provider_requests_per_attempt':100,'max_concurrent_provider_requests':4}}}
    commitment={k:proof._ORIGINAL[k] for k in ('projection_sha256','catalog_sha256')} if original else {'projection_sha256':'1'*64,'catalog_sha256':'2'*64}
    plan={'image':flow.IMAGE_ID,'base_gateway_profile_sha256':'f'*64,'success_capture':False,'notes':{'request_sha256':proof._canonical(request)},
        'task_commitments':{scenario+'/'+task:commitment},'budget':{'agent_id':'codex','reader_effort':'low',
            'reader_timeout_seconds':900,'source_timeout_seconds':900,'evaluation_timeout_seconds':120,'source_max_attempts':2}}
    seal={'request_sha256':proof._canonical(request),'execution_helpers':{}}
    for name in proof.HELPERS:
        raw=(REPO/'tools/rsi_memory_study'/name).read_bytes()
        path=directory/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw);seal['execution_helpers'][name]=proof._sha(raw)
    files={}
    for name in proof.MODULES:
        raw=(REPO/'src/agent_memory_lab'/name).read_bytes();path=directory/stage/'implementation-source'/name
        path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw);files[name]=proof._sha(raw)
    _write(directory/stage/'implementation.json',{'schema_version':'memory-probe-local-implementation-v1','source_archive':'implementation-source','files':files})
    wrap=flow.CodexLowReviewWorkflowWrapper(flow.workflow_selection(),
        lambda a:DiagnosticAgent(a,directory/stage/'diagnostics/cell.json',observe_codex_low_review_workflow=True),
        receipt_path=directory/stage/'workflow-receipts/cell.json')
    agent=CodexCodingAgent(executable='/usr/local/bin/codex',model='gpt-5.6-sol',externally_sandboxed=True)
    start=StartCodingTaskSessionRequest('run','memory-probe-v1-'+scenario+'-'+task,task,1,public)
    session=wrap.build(agent,lambda a:a).start_coding_task_session(start);transport=_Transport()
    session.run_agent_phase(AgentPhaseRequest('attempt',public,AttemptPolicy(1,900)),transport)
    session.finalize(FinalizeCodingTaskSessionRequest(task),transport)
    meta=wrap.metadata();receipt=meta['observed_receipt'];observations=[r['native_process']['codex_low_review_native'] for r in receipt['stages']]
    configured=flow.workflow_descriptor(flow.workflow_selection())
    plan['notes'].update(agent_workflow=configured,agent_workflow_descriptor_sha256=_write(directory/'agent-workflow.json',{'configured':configured,'application_status':'configured_only_not_application_proof'}))
    rows=[{'sequence_number':i+1,'exit_code':0,'input_sha256':o['input_sha256'],'input_bytes':o['input_bytes'],
        'stdout_sha256':o['stream_sha256'],'stdout_bytes':o['stream_bytes'],'started_monotonic':10.+100*i,'ended_monotonic':90.+100*i,
        'remaining_parent_seconds_at_start':891.-100*i,'lifecycle_proven':True,'codex_low_review_native':deepcopy(o),
        'native_argument':flow.codex_low_review_native_argument_observation(binding.expected_effective_arguments((public+flow.BASE_SUFFIX)+(flow.IMPLEMENTATION_SUFFIX if i==0 else flow.REVIEW_SUFFIX)),layer='effective')} for i,o in enumerate(observations)]
    shared={'schema':'rsi-memory-v1.workflow-shared-phase-evidence/v1','status':'observed','workflow_id':flow.WORKFLOW_ID,
        'attempt_id':'attempt','grant_id':'attempt:grant','outer_session_id':session.agent_session_id,'coding_task_id':task,'provider':'codex',
        'model_runtime_observation_content_sha256':'c'*64,'resolved_agent_phase_timeout_seconds':900,'agent_started_monotonic':1.,
        'agent_deadline_monotonic':901.,'agent_ended_monotonic':200.,'grant_state_transitions':['active','revoking','revoked'],
        'max_provider_requests_per_attempt':100,'max_concurrent_provider_requests':4,'model_request_count':4,
        'per_role_gateway_request_counts':None,'raw_provider_output_persisted':False,'transcripts':rows}
    for k in ('grant_revoked','streams_drained','environment_quiescent','usage_observed','transcript_segment_sealed','usage_segment_sealed',
        'gateway_policy_compliant','model_usage_segment_sealed','oauth_usage_segment_sealed','agent_process_streams_drained','model_gateway_streams_drained','oauth_gateway_streams_drained'):shared[k]=True
    for k in ('active_request_count_at_seal','gateway_active_request_count_at_seal','process_active_count_at_seal','model_active_request_count_at_seal','oauth_active_request_count_at_seal'):shared[k]=0
    semantic={**proof._ORIGINAL_FIXED,'evaluation_request_context_sha256':'e'*64} if original else {'evaluator_id':'public-evaluator',**{k:'e'*64 for k in proof._SEMANTIC-{'evaluator_id'}}}
    telemetry={'source':False,'success_capture':False,'session_id':session.agent_session_id,'cleanup_proven':True,'agent_workflow':meta,
        'phases':[{'stage':'diagnostic','result':'CandidateCompleted','elapsed_seconds':199.,'workflow_shared_phase':shared,
            'gateway_runtime':{'status':'observed','content_sha256':'c'*64,'requested_model_id':'gpt-6.1-sol','resolved_model_id':'gpt-6.1-sol',
                'parameters':dict(flow.PARAMETERS),'inference_parameter_capture_complete':True,'inference_request_count':4,'model_request_count':4}},
            {'stage':'evaluation','result':'LearningOperationCompleted','elapsed_seconds':1.},{'stage':'close','result':'LearningOperationCompleted','elapsed_seconds':1.}],
        'attempts':[{'attempt_id':'attempt','requested_effort':'low','agent_session_id':session.agent_session_id,'evaluation_id':'evaluation','evaluation_reused':False,
            'infrastructure_failure':False,'candidate_snapshot_sha256':'d'*64,'evaluated_snapshot_sha256':'d'*64,
            'evaluation_semantic_commitment':semantic,'target_passed':quality,'regression_passed':True}],
        'provenance':{'coding_task_id':task,'agent_image':flow.IMAGE_ID,'scenario_content_sha256':commitment['projection_sha256'],
            'catalog_sha256':commitment['catalog_sha256'],'source_revision':proof._ORIGINAL['source_revision'] if original else 'public-revision',
            'evaluation_semantic_commitment':semantic}}
    client={'client_id':binding.CLIENT_ID,'profile_id':flow.PROFILE_ID,'cli_version':binding.CLI_VERSION,'image_content_id':flow.IMAGE_ID,
        'platform':'linux/arm64','hook_support':'unsupported_unqualified','capture_support':'unsupported_unqualified','memory_support':'unsupported_unqualified',
        'native_model_slot':'existing_validated_gpt5.6_to_exact_sol61_low_before_spawn'}
    plan['notes']['native_client_sha256']=_write(directory/'native-client.json',client)
    telemetry['native_client']=client
    actual={'run_id':'run','status':'completed','target_pass':quality,'regression_pass':True,'cleanup_proven':True}
    return dict(assignment=row,actual=actual,telemetry=telemetry,directory=directory,root=root,seal=seal,
        variant={'status':'verified','mechanism_id':'none','body_sha256':None},request=request,plan=plan,verified_budget=budget)


def _sync_receipt(f):
    meta=f['telemetry']['agent_workflow'];rawpath=Path(meta['receipt_path'])
    meta['receipt_sha256']=_write(rawpath,meta['observed_receipt'])


def test_real_driver_fake_transport_complete_frozen_chain(tmp_path):
    f=_fixture(tmp_path);got=proof.verify_codex_low_review_workflow_chain(**f)
    assert got['status']=='verified',got['evidence_issues']
    assert got['mechanism_complete'] is True and len(set(got['native_thread_sha256s']))==2
    assert got['remaining_parent_seconds_at_review_start']==791.
    assert got['semantic_check_execution']=='unknown' and got['independent_reasoning']=='not_established'
    assert got['per_role_gateway_request_counts'] is None and got['messages_v3_inherited'] is False


@pytest.mark.parametrize('quality',[False,True])
def test_original_full_fixed_semantics_quality_is_not_proof(tmp_path,quality):
    f=_fixture(tmp_path,original=True,quality=quality);got=proof.verify_codex_low_review_workflow_chain(**f)
    assert got['status']=='verified',got['evidence_issues']
    assert got['target_pass'] is quality


@pytest.mark.parametrize('damage',["review_missing","review_no_output","same_native_session","resume","input_prefix","remaining",
    "overlap","parent900","requestcap","bool_count","wire_effort","gateway_unknown","formal_feedback","summary_forwarded",
    "role_calls","close_active","reused_evaluation","snapshot","dynamic_context","archive","helper","descriptor","memory",
    "native_legacy_client","whole_argv_not_claimed","bool_parentcap"])
def test_chain_rejects_tampered_or_missing_actual_metadata(tmp_path,damage):
    f=_fixture(tmp_path);t=f['telemetry'];r=t['agent_workflow']['observed_receipt'];shared=t['phases'][0]['workflow_shared_phase']
    if damage=='review_missing':r['stages'].pop()
    elif damage=='review_no_output':r['stages'][1]['native_process']['codex_low_review_native']['result_output_tokens']=0
    elif damage=='same_native_session':r['stages'][1]['native_process']['codex_low_review_native']['native_thread_sha256']=r['stages'][0]['native_process']['codex_low_review_native']['native_thread_sha256']
    elif damage=='resume':r['stages'][1]['native_process']['codex_low_review_native']['resume']=True
    elif damage=='input_prefix':r['baseline_input_sha256']='0'*64
    elif damage=='remaining':shared['transcripts'][1]['remaining_parent_seconds_at_start']=900
    elif damage=='overlap':shared['transcripts'][1]['started_monotonic']=80.
    elif damage=='parent900':shared['agent_deadline_monotonic']=1801.
    elif damage=='requestcap':f['verified_budget']['attempt_policy']['model']['max_provider_requests_per_attempt']=200
    elif damage=='bool_count':r['stages'][1]['native_process']['codex_low_review_native']['completion_events']['turn.completed']=True
    elif damage=='wire_effort':t['phases'][0]['gateway_runtime']['parameters']['reasoning_effort']='medium'
    elif damage=='gateway_unknown':t['phases'][0]['gateway_runtime']['inference_parameter_capture_complete']=False
    elif damage=='formal_feedback':r['formal_feedback_forwarded']=True
    elif damage=='summary_forwarded':r['proposer_output_forwarded']=True
    elif damage=='role_calls':r['stages'][1]['input_pairing']['phase_call_count']=2
    elif damage=='close_active':shared['active_request_count_at_seal']=1
    elif damage=='reused_evaluation':t['attempts'][0]['evaluation_reused']=True
    elif damage=='snapshot':t['attempts'][0]['evaluated_snapshot_sha256']='0'*64
    elif damage=='dynamic_context':t['provenance']['evaluation_semantic_commitment']=dict(t['provenance']['evaluation_semantic_commitment'],evaluation_request_context_sha256='0'*64)
    elif damage=='archive':(f['directory']/f['request']['stage']/'implementation-source'/proof.MODULE).write_text('tampered')
    elif damage=='helper':(f['directory']/'diagnostics.py').write_text('tampered')
    elif damage=='descriptor':f['plan']['notes']['agent_workflow_descriptor_sha256']='0'*64
    elif damage=='memory':f['assignment']['memory']={}
    elif damage=='native_legacy_client':f['request']['native_client']='codex01591-none-v1'
    elif damage=='whole_argv_not_claimed':shared['provider']='claude_code'
    elif damage=='bool_parentcap':f['verified_budget']['target_max_attempts']=True
    _sync_receipt(f);got=proof.verify_codex_low_review_workflow_chain(**f)
    assert got['status']=='unproven' and got['evidence_issues']
    assert got['mechanism_complete'] is None


@pytest.mark.parametrize('field',['projection_sha256','catalog_sha256','source_revision','fixed_evaluator','missing_context'])
def test_original_semantic_change_cannot_borrow_own_plan_join(tmp_path,field):
    f=_fixture(tmp_path,original=True);pv=f['telemetry']['provenance'];a=f['telemetry']['attempts'][0]
    if field in ('projection_sha256','catalog_sha256'):
        key='scenario_content_sha256' if field=='projection_sha256' else field
        pv[key]='0'*64;f['plan']['task_commitments'][f['assignment']['scenario_id']+'/'+f['assignment']['task_id']][field]='0'*64
    elif field=='source_revision':pv[field]='changed'
    else:
        semantic=dict(a['evaluation_semantic_commitment'])
        if field=='fixed_evaluator':semantic['evaluator_runtime_sha256']='0'*64
        else:semantic['evaluation_request_context_sha256']=None
        a['evaluation_semantic_commitment']=semantic;pv['evaluation_semantic_commitment']=semantic
    got=proof.verify_codex_low_review_workflow_chain(**f)
    assert got['status']=='unproven'


def test_missing_receipt_does_not_erase_raw_quality_flags_or_fabricate_stage2(tmp_path):
    f=_fixture(tmp_path,quality=False);Path(f['telemetry']['agent_workflow']['receipt_path']).unlink()
    got=proof.verify_codex_low_review_workflow_chain(**f)
    assert got['status']=='unproven' and got['target_pass'] is False and got['regression_pass'] is True
    assert got['mechanism_complete'] is None


def test_unsupported_archive_expression_fails_closed_without_execution(tmp_path):
    f=_fixture(tmp_path);path=f['directory']/f['request']['stage']/'implementation-source'/proof.MODULE
    path.write_text("BASE_SUFFIX=__import__('os').system('false')\n")
    implpath=f['directory']/f['request']['stage']/'implementation.json';impl=json.loads(implpath.read_bytes())
    impl['files'][proof.MODULE]=proof._sha(path.read_bytes());_write(implpath,impl)
    assert proof.verify_codex_low_review_workflow_chain(**f)['status']=='unproven'


def test_invalid_native_observation_payload_is_not_echoed_by_proof(tmp_path):
    f=_fixture(tmp_path)
    f['telemetry']['agent_workflow']['observed_receipt']['stages'][1]['native_process']['codex_low_review_native']['raw_body']='FORBIDDEN_RAW_NATIVE_PAYLOAD'
    _sync_receipt(f)
    got=proof.verify_codex_low_review_workflow_chain(**f)
    assert got['status']=='unproven' and 'FORBIDDEN_RAW_NATIVE_PAYLOAD' not in json.dumps(got)


@pytest.mark.parametrize('damage',['sdk_argv','effective_argv','arglayer','missing_lowbinder','missing_imagehelper',
    'lock_hash','legacy_binding','wrong_plan_effort','wire_zero_boolean','role_usage_boolean','completion_failed',
    'two_completed_events','no_assistant','borrow_claude_observation'])
def test_codex_finite_cli_and_binding_evidence_cannot_be_borrowed(tmp_path,damage):
    f=_fixture(tmp_path);t=f['telemetry'];r=t['agent_workflow']['observed_receipt'];shared=t['phases'][0]['workflow_shared_phase']
    obs=r['stages'][1]['native_process']['codex_low_review_native']
    if damage=='sdk_argv':r['stages'][1]['native_process']['native_argument']['argv_sha256']='0'*64
    elif damage=='effective_argv':shared['transcripts'][1]['native_argument']['argv_sha256']='0'*64
    elif damage=='arglayer':shared['transcripts'][1]['native_argument']['layer']='sdk'
    elif damage=='missing_lowbinder':(f['directory']/f['request']['stage']/'implementation-source'/proof.BINDING).unlink()
    elif damage=='missing_imagehelper':(f['directory']/'codex01591_image.py').unlink()
    elif damage=='lock_hash':f['request']['native_client_solver_lock']['sha256']='0'*64
    elif damage=='legacy_binding':t['native_client']['native_model_slot']='existing_trusted_gpt5.6_slot_to_exact_sol61_before_spawn'
    elif damage=='wrong_plan_effort':f['plan']['budget']['reader_effort']='medium'
    elif damage=='wire_zero_boolean':t['phases'][0]['gateway_runtime']['parameters']['parallel_tool_calls']=0
    elif damage=='role_usage_boolean':obs['result_output_tokens']=True
    elif damage=='completion_failed':obs['completion_events']['turn.failed']=1
    elif damage=='two_completed_events':obs['completion_events']['turn.completed']=2
    elif damage=='no_assistant':obs['assistant_message_count']=0
    elif damage=='borrow_claude_observation':obs['schema']='rsi-memory-v1.claude-review-native/v1'
    _sync_receipt(f)
    got=proof.verify_codex_low_review_workflow_chain(**f)
    assert got['status']=='unproven' and got['mechanism_complete'] is None


def test_sdk_and_effective_argv_hashes_are_distinct_but_inputs_and_native_output_match(tmp_path):
    f=_fixture(tmp_path);r=f['telemetry']['agent_workflow']['observed_receipt'];rows=f['telemetry']['phases'][0]['workflow_shared_phase']['transcripts']
    for native,tr in zip((x['native_process'] for x in r['stages']),rows):
        assert native['native_argument']['argv_sha256']!=tr['native_argument']['argv_sha256']
        assert native['native_argument']['input_sha256']==tr['native_argument']['input_sha256']
    assert proof.verify_codex_low_review_workflow_chain(**f)['status']=='verified'


@pytest.mark.parametrize('damage',['duplicate_json','nonfinite_json','oversize_receipt','syntax_error_archive'])
def test_malformed_or_unbounded_archive_returns_unproven_without_execution(tmp_path,damage):
    f=_fixture(tmp_path);meta=f['telemetry']['agent_workflow'];path=Path(meta['receipt_path'])
    if damage=='duplicate_json':path.write_bytes(b'{"schema":"x","schema":"y"}')
    elif damage=='nonfinite_json':path.write_bytes(b'{"value":NaN}')
    elif damage=='oversize_receipt':path.write_bytes(b' '*(65536+1))
    else:
        module=f['directory']/f['request']['stage']/'implementation-source'/proof.MODULE
        module.write_text('invalid python (')
    got=proof.verify_codex_low_review_workflow_chain(**f)
    assert got['status']=='unproven' and got['evidence_issues']
    assert got['target_pass'] is True and got['mechanism_complete'] is None


@pytest.mark.parametrize('field',['status','requested_model_id','inference_parameter_capture_complete','inference_request_count'])
def test_partial_wire_never_returns_actual_low_configuration(tmp_path,field):
    f=_fixture(tmp_path);wire=f['telemetry']['phases'][0]['gateway_runtime']
    wire[field]={'status':'unavailable','requested_model_id':'another-model','inference_parameter_capture_complete':False,'inference_request_count':0}[field]
    got=proof.verify_codex_low_review_workflow_chain(**f)
    assert got['status']=='unproven' and got['actual_model_id'] is None and got['actual_parameters'] is None
