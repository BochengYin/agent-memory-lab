"""Offline hash/identity tampering tests; no native, Docker, provider, or oracle."""
from copy import deepcopy
import hashlib
import json

import pytest

from agent_memory_lab.execution import public_checker_challenges as host
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_challenge_workflow as flow
from tools.rsi_memory_study import public_challenges_report as proof


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2).encode()+b'\n')
    return proof._sha(path.read_bytes())


def _batch(stage, source, expected=None, *, eligible=True):
    request=host.PublicCheckerChallengeRequest('run','attempt',stage,proof._sha(source),expected)
    req=request.as_dict(remaining_seconds=800)
    manifest,digest,sources=host.plan_checker_sources(source)
    rows=[]
    for index,(ident,code) in enumerate(sources):
        category='assertion_failure' if stage=='baseline' and eligible else 'pass'
        rows.append({'variant_id':ident,'source_sha256':proof._sha(code),'source_bytes':len(code),
            'classification':category,'exception_type':'AssertionError' if category=='assertion_failure' else None,
            'system_exit_code':None,'started_monotonic':2.+index,'ended_monotonic':2.5+index,'timeout_seconds':5.,
            'exit_code':1 if category=='assertion_failure' else 0,'timed_out':False,'process_reaped':True,
            'streams_drained':True,'process_group_quiescent':True,'stdout':'','stderr':'','stdout_bytes':0,'stderr_bytes':0,
            'stdout_sha256':proof._sha(''),'stderr_sha256':proof._sha(''),'stdout_truncated':False,'stderr_truncated':False,'sandbox_argv_sha256':'f'*64})
    precommit={'schema':'rsi-memory-v1.public-checker-challenge-precommit/v1','request_sha256':proof._canonical(req),
        'variant_manifest':manifest,'variant_manifest_sha256':digest,'committed_monotonic':1.5,
        'workspace_before_sha256':'b'*64,'parse_error':None,'registered_test_paths_manifest_sha256':proof._canonical({})}
    payload={'schema':host.RECEIPT_SCHEMA,'request':req,'request_sha256':proof._canonical(req),
        'spec_sha256':host.PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256,'runner_source_sha256':host.PUBLIC_CHECKER_RUNNER_SHA256,
        'variant_manifest':manifest,'variant_manifest_sha256':digest,'precommit':precommit,'results':rows,
        'workspace_before_sha256':'b'*64,'workspace_after_sha256':'b'*64,'workspace_unchanged':True,
        'registered_test_paths_manifest':{},'registered_test_paths_manifest_sha256':proof._canonical({}),
        'registered_test_paths_batch_unchanged':True,'registered_test_paths_unchanged':True,
        'registered_test_paths_scope':'registered test-path policy only; test/tests directory segments and test_*.py/*_test.py',
        'started_monotonic':1.,'ended_monotonic':4.+len(rows),'runner_deadline_monotonic':801.,
        'runner_clock_scope':'container_monotonic; outer process is bounded by the original host lease deadline',
        'host_batch_process_count':1,'registered_check_count':len(rows),'sandbox_child_process_count':len(rows),'bwrap_path':host.BWRAP_PATH,'bwrap_sha256':host.BWRAP_SHA256,
        'python_path':host.PYTHON_PATH,'sandbox_policy':'readonly-visible-workspace-no-network-no-home-no-credentials/v1',
        'classification_scope':'bootstrap-exception-category-not-adversarial-code-or-semantic-attestation',
        'author_runtime_readonly_proven':False,'mutants_are_oracles':False}
    host.validate_public_checker_receipt(payload)
    return payload


def _fixture(tmp_path, *, eligible=True, quality=True, zero_variants=False, registered_changed=False, binary_output=False, not_run=False, registered_test_count=0):
    root,directory,stage=tmp_path,tmp_path/'stage','stage-test'
    row={'cell_id':'cell','role':'calibration','arm':'none','scenario_id':'memory-probe-synthetic-v2','task_id':'numeric-public-v1','family':'numeric','repetition':1}
    request={'stage':stage,'native_client':flow.CLIENT_ID,'profile_id':flow.PROFILE_ID,'native_client_solver_lock':{'path':'solver.lock','sha256':'f'*64},
        'source_seconds':900,'reader_seconds':900,'idle_seconds':800,'evaluation_seconds':120,'source_attempts':2,'agent_workflow':flow.workflow_selection(),'cells':[row]}
    budget={'source_seconds':900,'reader_seconds':900,'diagnostic_no_progress_seconds':800,'evaluation_seconds':120,'source_max_attempts':2,'target_max_attempts':1,
        'attempt_policy':{'model':{'max_provider_requests_per_attempt':100,'max_concurrent_provider_requests':4}}}
    plan={'image':flow.IMAGE_ID,'base_gateway_profile_sha256':'f'*64,'success_capture':False,'notes':{'request_sha256':proof._canonical(request)},
        'task_commitments':{row['scenario_id']+'/'+row['task_id']:{'projection_sha256':'1'*64,'catalog_sha256':'2'*64}},
        'budget':{'agent_id':'codex','reader_effort':'medium','reader_timeout_seconds':900,'source_timeout_seconds':900,'evaluation_timeout_seconds':120,'source_max_attempts':2}}
    seal={'request_sha256':proof._canonical(request),'execution_helpers':{}}
    for name in ('public_challenges_report.py','report.py','profiles.py','diagnostics.py'):
        raw=('# frozen '+name).encode(); path=directory/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw);seal['execution_helpers'][name]=proof._sha(raw)
    files={}
    for name in ('experiment_orchestrator/memory_probe_codex_challenge_workflow.py','execution/public_checker_challenges.py','execution/test_first_host_witness.py','implementations/execution/production_docker.py'):
        path=directory/stage/'implementation-source'/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(('# frozen '+name).encode());files[name]=proof._sha(path.read_bytes())
    _write(directory/stage/'implementation.json',{'schema_version':'memory-probe-local-implementation-v1','source_archive':'implementation-source','files':files})
    binding={'client_id':flow.CLIENT_ID,'profile_id':flow.PROFILE_ID,'cli_version':'codex-cli 0.159.1','image_content_id':flow.IMAGE_ID,'platform':'linux/arm64',
        'hook_support':'unsupported_unqualified','capture_support':'unsupported_unqualified','memory_support':'unsupported_unqualified','task_prompt_policy':'unchanged_original_solver_suffix','native_model_slot':'existing_trusted_gpt5.6_slot_to_exact_sol61_before_spawn'}
    plan['notes']['native_client_sha256']=_write(directory/'native-client.json',binding)
    source=b'def value(x, option=True):\n    return x\nassert value(1, option=True) == 2\n' if not zero_variants else b'assert False\n'
    baseline=_batch('baseline',source,eligible=eligible);final=_batch('final',source,baseline['variant_manifest_sha256'])
    if registered_test_count:
        tests={f'package/public_contracts/tests/registered_scale_suite/long_metadata_directory_name/test_registered_public_contract_metadata_path_{index:04d}.py':{'sha256':proof._sha(str(index)),'bytes':123,'mode':0o644} for index in range(registered_test_count)}
        for payload in (baseline,final):
            payload.update(registered_test_paths_manifest=deepcopy(tests),registered_test_paths_manifest_sha256=proof._canonical(tests))
            payload['precommit']['registered_test_paths_manifest_sha256']=proof._canonical(tests)
    if registered_changed:
        tests={'tests/test_public.py':{'sha256':'f'*64,'bytes':2,'mode':0o644}}
        final.update(registered_test_paths_manifest=tests,registered_test_paths_manifest_sha256=proof._canonical(tests),registered_test_paths_unchanged=False)
        final['precommit']['registered_test_paths_manifest_sha256']=proof._canonical(tests)
    if binary_output:
        for payload in (baseline,final):
            payload['results'][0].update(stdout='\ufffd',stdout_bytes=1,stdout_sha256=proof._sha(b'\xff'),stdout_truncated=False)
    if not_run:
        last=final['results'][-1]
        last.update(classification='not_run_deadline',exception_type=None,system_exit_code=None,exit_code=None,timed_out=False,
            timeout_seconds=0.,ended_monotonic=last['started_monotonic'],process_reaped=False,streams_drained=False,process_group_quiescent=False,sandbox_argv_sha256=None)
        final['sandbox_child_process_count']-=1
    batches=[baseline,final]; process_rows=[]
    for i,kind in enumerate(('native','host_public_checker','native','host_public_checker')):
        process_rows.append({'sequence_number':i+1,'process_kind':kind,'exit_code':0,'started_monotonic':10.+20*i,'ended_monotonic':20.+20*i,
            'lifecycle_proven':True,'arguments_sha256':proof._sha(str(i)),'stdout_sha256':proof._sha(str(i)),'stdout_bytes':100,'stderr_sha256':proof._sha(''),'stderr_bytes':0})
    shared={'schema':'rsi-memory-v1.public-checker-shared-phase-evidence/v1','status':'observed','attempt_id':'attempt','grant_id':'attempt:grant',
        'outer_session_id':'outer','coding_task_id':row['task_id'],'provider':'codex','model_runtime_observation_content_sha256':'c'*64,
        'resolved_agent_phase_timeout_seconds':900,'agent_started_monotonic':1.,'agent_deadline_monotonic':901.,'agent_ended_monotonic':90.,
        'grant_state_transitions':['active','revoking','revoked'],'raw_provider_output_persisted':False,'max_provider_requests_per_attempt':100,
        'max_concurrent_provider_requests':4,'model_request_count':4,'native_processes':2,'host_batch_processes':2,'transcripts':process_rows}
    for name in ('grant_revoked','streams_drained','environment_quiescent','usage_observed','transcript_segment_sealed','usage_segment_sealed','gateway_policy_compliant','model_usage_segment_sealed','oauth_usage_segment_sealed','agent_process_streams_drained','model_gateway_streams_drained','oauth_gateway_streams_drained'):shared[name]=True
    for name in ('active_request_count_at_seal','gateway_active_request_count_at_seal','process_active_count_at_seal','model_active_request_count_at_seal','oauth_active_request_count_at_seal'):shared[name]=0
    for index,batch in enumerate(batches):
        phase_row=process_rows[1+2*index]
        args=host.build_public_checker_process_arguments(host.PublicCheckerChallengeRequest(**{k:v for k,v in batch['request'].items() if k not in ('schema','remaining_seconds')}),remaining_seconds=batch['request']['remaining_seconds'])
        phase_row.update(stage='baseline' if index==0 else 'final',host_request_sha256=batch['request_sha256'],arguments_sha256=proof._canonical(list(args)),host_run_id='run',checker_sha256=proof._sha(source),host_spec_sha256=host.PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256,expected_manifest_sha256=batch['request']['expected_manifest_sha256'])
        batch.update(host_phase_deadline_monotonic=901.,host_process_sequence_number=phase_row['sequence_number'],host_process_started_monotonic=phase_row['started_monotonic'],host_process_ended_monotonic=phase_row['ended_monotonic'],
            host_process_argv_sha256=phase_row['arguments_sha256'],host_process_stderr_sha256=proof._sha(''),grant_id='attempt:grant',grant_reactivated=False,native_process=False,model_requests_added_by_host=0)
        stream=proof._host_stream(batch);digest=proof._sha(stream)
        batch['host_process_stdout_sha256']=phase_row['stdout_sha256']=digest;phase_row['stdout_bytes']=len(stream)
        batch['host_process_output_evidence']={'output_limit_bytes':4194304,'output_limit_exceeded':False,'termination_requested':False,'process_reaped':True,'streams_drained':True,'process_group_quiescent':True,
            'stdout':{'observed_bytes':len(stream),'captured_bytes':len(stream),'observed_sha256':digest,'truncated':False},
            'stderr':{'observed_bytes':0,'captured_bytes':0,'observed_sha256':proof._sha(''),'truncated':False}}
    public='Public request Unicode 雪.';base=public+flow.BASE_SUFFIX
    report=host.PublicCheckerChallengeResult(baseline).public_report
    context=flow.HOST_CONTEXT_PREFIX+report+flow.HOST_CONTEXT_SUFFIX
    context_meta={'schema':'rsi-memory-v1.host-public-check-context/v1','report_sha256':proof._sha(report),'report_bytes':len(report.encode()),'frame_sha256':proof._sha(flow.HOST_CONTEXT_PREFIX+flow.HOST_CONTEXT_SUFFIX),'context_sha256':proof._sha(context),'context_bytes':len(context.encode()),'source':'baseline_host_batch','formal_feedback':False,'oracle':False}
    stages=[];native_diagnostics=[]
    for index,suffix in enumerate((flow.AUTHOR_SUFFIX,flow.IMPLEMENTER_SUFFIX+context)):
        composed=base+suffix;digest=proof._sha(composed);size=len(composed.encode());role='test_author' if index==0 else 'implementation'
        pairing={'role':role,'child_session_id':'child'+str(index),'attempt_id':'attempt','baseline_input_sha256':proof._sha(base),'baseline_input_bytes':len(base.encode()),'suffix_sha256':proof._sha(suffix),'suffix_bytes':len(suffix.encode()),'session_start_input_sha256':digest,'session_start_input_bytes':size,'initial_phase_input_sha256':digest,'initial_phase_input_bytes':size,'append_count':1,'phase_call_count':1}
        for name in ('prefix_preserved','initial_phase_request_observed','paired_input_hashes_match','delegate_result_returned','local_finalization_returned'):pairing[name]=True
        stages.append({'role':role,'typed_completed':True,'input_pairing':pairing,'native_process':{'process_ordinal':index+1,'transport_returned':True,'exit_code':0,'input_sha256':digest,'input_bytes':size,'native_thread_sha256':proof._sha('thread'+str(index)),'completion_events':{'thread.started':1,'turn.completed':1,'turn.failed':0,'error':0}}})
        process_rows[2*index].update(input_sha256=digest,input_bytes=size)
        native_diagnostics.append({'status':'returned','exit_code':0,'stdout_bytes':100,'stderr_bytes':0,'event_counts':{'thread.started':1,'turn.completed':1},'codex_public_native_argument':{'schema':'rsi-memory-v1.codex-public-native-argument/v1','scope':'public_native_argument_not_provider_wire_prompt','input_sha256':digest,'input_bytes':size}})
    spec=flow.workflow_descriptor(flow.workflow_selection())['host_witness_spec'];specsha=proof._sha(json.dumps(spec,sort_keys=True,separators=(',',':'),ensure_ascii=True))
    endpoints=[]
    for index,name in enumerate(('baseline','after_author','final')):
        endpoints.append({'schema':'rsi-memory-v1.test-first-host-witness-summary/v1','spec_sha256':specsha,'scope':spec['scope'],'attempt_id':'attempt','stage':name,'deadline_monotonic':901.,
            'started_monotonic':(2.,21.,61.)[index],'ended_monotonic':(3.,22.,62.)[index],'manifest_sha256':str(index)*64,'entry_count':1 if index==0 else 2,'file_count':1 if index==0 else 2,
            'total_file_bytes':10 if index==0 else 10+len(source),'checker_sha256':None if index==0 else proof._sha(source),'checker_bytes':None if index==0 else len(source),'checker_mode':None if index==0 else 0o644,'baseline_checker_absent':True,'author_only_checker_added':None if index==0 else True,'final_checker_matches_author':True if index==2 else None})
    mechanical=eligible and not zero_variants and not registered_changed and not not_run
    receipt={'schema':flow.RECEIPT_SCHEMA,'workflow':flow.workflow_descriptor(flow.workflow_selection()),'run_id':'run','scenario_id':'memory-probe-v1-'+row['scenario_id']+'-'+row['task_id'],'coding_task_id':row['task_id'],'task_position':1,'outer_session_id':'outer','attempt_id':'attempt',
        'original_input_sha256':proof._sha(public),'original_input_bytes':len(public.encode()),'baseline_input_sha256':proof._sha(base),'baseline_input_bytes':len(base.encode()),'baseline_descriptor':flow.baseline_descriptor(),'formal_phase_call_count':1,'stages':stages,'host_endpoints':endpoints,'host_batches':batches,'baseline_host_context':context_meta,
        'author_output_forwarded':False,'formal_feedback_forwarded':False,'host_public_results_forwarded':True,'completed':True,'mechanism_eligible':mechanical,'eligibility_reasons':[] if mechanical else ['host_mechanical_coverage_or_preservation_not_met'],'local_finalization_returned':True,'author_runtime_read_only_proven':False,'oracle_semantic_validity':'unknown'}
    semantic={'evaluator_id':'public-evaluator',**{k:'e'*64 for k in proof._SEMANTIC-{'evaluator_id'}}}
    telemetry={'native_client':binding,'session_id':'outer','source':False,'success_capture':False,'cleanup_proven':True,
        'phases':[{'stage':'diagnostic','result':'CandidateCompleted','elapsed_seconds':89.,'workflow_shared_phase':shared,'gateway_runtime':{'status':'observed','content_sha256':'c'*64,'requested_model_id':'gpt-6.1-sol','resolved_model_id':'gpt-6.1-sol','parameters':flow.PARAMETERS,'inference_parameter_capture_complete':True,'inference_request_count':4,'model_request_count':4}},
            {'stage':'evaluation','result':'LearningOperationCompleted','elapsed_seconds':1.},{'stage':'close','result':'LearningOperationCompleted','elapsed_seconds':1.}],
        'attempts':[{'attempt_id':'attempt','agent_session_id':'outer','requested_effort':'medium','evaluation_id':'eval','evaluation_reused':False,'infrastructure_failure':False,'candidate_snapshot_sha256':'d'*64,'evaluated_snapshot_sha256':'d'*64,'evaluation_semantic_commitment':semantic,'target_passed':quality,'regression_passed':True}],
        'provenance':{'coding_task_id':row['task_id'],'source_revision':'fixed','agent_image':flow.IMAGE_ID,'scenario_content_sha256':'1'*64,'catalog_sha256':'2'*64,'evaluation_semantic_commitment':semantic}}
    path=directory/stage/'workflow-receipts'/'cell.json'
    telemetry['agent_workflow']={'configured':receipt['workflow'],'receipt_path':str(path),'receipt_sha256':_write(path,receipt),'observed_receipt':receipt,'application_status':'completed'}
    diagnostics={'schema':'rsi-memory-v1.transport-diagnostics/v1','recording_failed':False,'processes':native_diagnostics,'public_checker_batches':[{'request':{k:v for k,v in b['request'].items() if k not in ('schema','remaining_seconds')},'receipt':b} for b in batches]}
    _write(directory/stage/'diagnostics'/'cell.json',diagnostics)
    actual={**row,'run_id':'run','status':'completed','cleanup_proven':True,'memory_content_sha256':None,'exposed':False,'target_pass':quality,'regression_pass':True}
    return {'assignment':row,'actual':actual,'telemetry':telemetry,'directory':directory,'root':root,'seal':seal,'variant':{'status':'verified','mechanism_id':'none','body_sha256':None},'request':request,'plan':plan,'verified_budget':budget}


def _sync(facts, *, diagnostics=False):
    meta=facts['telemetry']['agent_workflow'];receipt=meta['observed_receipt'];meta['receipt_sha256']=_write(__import__('pathlib').Path(meta['receipt_path']),receipt)
    if diagnostics:
        path=facts['directory']/facts['request']['stage']/'diagnostics'/'cell.json'
        value=json.loads(path.read_bytes())
        value['public_checker_batches']=[{'request':{k:v for k,v in b['request'].items() if k not in ('schema','remaining_seconds')},'receipt':b} for b in receipt['host_batches']]
        _write(path,value)


@pytest.mark.parametrize('eligible,quality,zero_variants',[(True,True,False),(False,True,False),(True,False,False),(True,True,True)])
def test_complete_chain_separates_integrity_mechanism_and_quality(tmp_path,eligible,quality,zero_variants):
    facts=_fixture(tmp_path,eligible=eligible,quality=quality,zero_variants=zero_variants)
    result=proof.verify_public_challenge_chain(**facts)
    assert result['evidence_issues']==[]
    assert result['status']=='verified'
    assert result['mechanism_eligible'] is (eligible and not zero_variants)
    assert result['target_pass'] is quality
    assert result['native_process_count']==2 and result['host_batch_count']==2 and result['actual_phase_process_count']==4
    assert result['checker_semantic_validity']==result['mutation_semantic_validity']=='unknown'


@pytest.mark.parametrize('tamper,issue',[
    ('missing_host','two_host_batches_unproven'),('fake_stream','host_actual_argv_or_full_stream_unproven'),
    ('precommit','host_typed_batch_invalid'),('argv','host_actual_argv_or_full_stream_unproven'),
    ('host_grant','host_request_or_grant_identity_invalid'),('reset900','single_900_grant_unproven'),
    ('duplicate_native','native_completion_or_freshness_unproven'),('native_input','paired_native_input_invalid'),
    ('context','actual_host_feedback_input_join_invalid'),('eligibility','mechanism_eligibility_selfreport_differs'),
    ('cleanup','cleanup_or_actual_identity_invalid'),('eval_snapshot','fresh_evaluation_or_snapshot_unproven'),
    ('wire','actual_medium_wire_unproven'),('missing_run_id','workflow_receipt_identity_invalid'),
    ('archive','implementation_module_hash_invalid'),('deadline','process_order_or_deadline_invalid'),
    ('unexecuted','host_typed_batch_invalid'),('unsupported_readonly','workflow_receipt_completion_unproven'),
])
def test_cross_layer_tampering_is_unproven(tmp_path,tamper,issue):
    facts=_fixture(tmp_path);receipt=facts['telemetry']['agent_workflow']['observed_receipt'];shared=facts['telemetry']['phases'][0]['workflow_shared_phase']
    if tamper=='missing_host':
        path=facts['directory']/facts['request']['stage']/'diagnostics'/'cell.json';value=json.loads(path.read_bytes());value['public_checker_batches'].pop();_write(path,value)
    elif tamper=='fake_stream':receipt['host_batches'][0]['host_process_stdout_sha256']='0'*64
    elif tamper=='precommit':receipt['host_batches'][0]['precommit']['variant_manifest_sha256']='0'*64
    elif tamper=='argv':shared['transcripts'][1]['arguments_sha256']='0'*64
    elif tamper=='host_grant':receipt['host_batches'][0]['grant_id']='extra:grant'
    elif tamper=='reset900':shared['agent_deadline_monotonic']+=900
    elif tamper=='duplicate_native':receipt['stages'][1]['native_process']['native_thread_sha256']=receipt['stages'][0]['native_process']['native_thread_sha256']
    elif tamper=='native_input':receipt['stages'][1]['input_pairing']['initial_phase_input_sha256']='0'*64
    elif tamper=='context':receipt['baseline_host_context']['context_sha256']='0'*64
    elif tamper=='eligibility':receipt['mechanism_eligible']=False
    elif tamper=='cleanup':facts['actual']['cleanup_proven']=False
    elif tamper=='eval_snapshot':facts['telemetry']['attempts'][0]['evaluated_snapshot_sha256']='0'*64
    elif tamper=='wire':facts['telemetry']['phases'][0]['gateway_runtime']['parameters']={**flow.PARAMETERS,'reasoning_effort':'high'}
    elif tamper=='missing_run_id':facts['actual'].pop('run_id')
    elif tamper=='archive':(facts['directory']/facts['request']['stage']/'implementation-source'/'execution/public_checker_challenges.py').write_text('changed')
    elif tamper=='deadline':shared['transcripts'][2]['started_monotonic']=shared['transcripts'][1]['ended_monotonic']-1
    elif tamper=='unexecuted':receipt['host_batches'][0]['results'][1]['process_reaped']=False
    elif tamper=='unsupported_readonly':receipt['author_runtime_read_only_proven']=True
    _sync(facts)
    result=proof.verify_public_challenge_chain(**facts)
    assert result['status']=='unproven' and result['mechanism_eligible'] is None
    assert issue in result['evidence_issues']


@pytest.mark.parametrize('bad',[None,[],{},True,{'stage':'../escape'}])
def test_missing_or_malformed_evidence_returns_issues(tmp_path,bad):
    result=proof.verify_public_challenge_chain(assignment=bad,actual=bad,telemetry=bad,directory=tmp_path,root=tmp_path,seal=bad,variant=bad,request=bad,plan=bad,verified_budget=bad)
    assert result['status']=='unproven' and result['evidence_issues']
    assert result['mechanism_eligible'] is None


@pytest.mark.parametrize("tamper", ["removed_checker", "changed_registered_test", "manifest_swap", "truncated_outer", "native_diag", "host_order", "boolean_request_limit"])
def test_independent_observers_and_preservation_are_required(tmp_path,tamper):
    facts=_fixture(tmp_path);receipt=facts['telemetry']['agent_workflow']['observed_receipt']
    if tamper=="removed_checker":receipt['host_endpoints'][2]['checker_sha256']='0'*64
    elif tamper=="changed_registered_test":receipt['host_batches'][1]['registered_test_paths_unchanged']=False
    elif tamper=="manifest_swap":receipt['host_batches'][1]['variant_manifest']['variants'][0]['source_sha256']='0'*64
    elif tamper=="truncated_outer":receipt['host_batches'][0]['host_process_output_evidence']['stdout']['truncated']=True
    elif tamper=="native_diag":
        path=facts['directory']/facts['request']['stage']/'diagnostics'/'cell.json';value=json.loads(path.read_bytes());value['processes'][1]['codex_public_native_argument']['input_sha256']='0'*64;_write(path,value)
    elif tamper=="host_order":receipt['host_batches'].reverse()
    elif tamper=="boolean_request_limit":facts['verified_budget']['attempt_policy']['model']['max_concurrent_provider_requests']=True
    _sync(facts,diagnostics=tamper!='native_diag')
    result=proof.verify_public_challenge_chain(**facts)
    assert result['status']=='unproven' and result['mechanism_eligible'] is None and result['evidence_issues']


def test_missing_complete_receipt_cannot_promote_to_quality_pass(tmp_path):
    facts=_fixture(tmp_path)
    __import__('pathlib').Path(facts['telemetry']['agent_workflow']['receipt_path']).unlink()
    result=proof.verify_public_challenge_chain(**facts)
    assert result['status']=='unproven' and result['mechanism_eligible'] is None
    assert 'workflow_receipt_missing' in result['evidence_issues']
    assert result['target_pass'] is True  # raw quality retained, never proof



def test_known_registered_test_change_is_protocol_violation_with_valid_quality(tmp_path):
    facts=_fixture(tmp_path,registered_changed=True)
    result=proof.verify_public_challenge_chain(**facts)
    assert result['status']=='verified' and result['evidence_issues']==[]
    assert result['mechanism_eligible'] is False and result['target_pass'] is True
    assert result['protocol_violations']==['registered_test_paths_changed']



def test_lossy_utf8_display_cannot_be_reencoded_as_the_raw_stream(tmp_path):
    facts=_fixture(tmp_path,binary_output=True)
    result=proof.verify_public_challenge_chain(**facts)
    assert result['status']=='verified' and result['evidence_issues']==[]
    assert result['mechanism_eligible'] is True
    row=facts['telemetry']['agent_workflow']['observed_receipt']['host_batches'][0]['results'][0]
    assert row['stdout_bytes']==1 and len(row['stdout'].encode())==3
    assert row['stdout_sha256']!=proof._sha(row['stdout'])



def test_known_unstarted_deadline_check_is_explicit_and_mechanically_ineligible(tmp_path):
    facts=_fixture(tmp_path,not_run=True)
    result=proof.verify_public_challenge_chain(**facts)
    assert result['status']=='verified' and result['evidence_issues']==[]
    assert result['mechanism_eligible'] is False and result['target_pass'] is True
    assert result['registered_check_counts']==[2,2]
    assert result['sandbox_child_process_counts']==[2,1]
    assert result['unstarted_check_counts']==[0,1]


@pytest.mark.parametrize('field,value',[('exit_code',0),('sandbox_argv_sha256','f'*64),('process_reaped',True),('stdout','fake')])
def test_unstarted_check_cannot_claim_execution_or_fake_empty_output(tmp_path,field,value):
    facts=_fixture(tmp_path,not_run=True)
    receipt=facts['telemetry']['agent_workflow']['observed_receipt']
    receipt['host_batches'][1]['results'][-1][field]=value
    _sync(facts,diagnostics=True)
    result=proof.verify_public_challenge_chain(**facts)
    assert result['status']=='unproven' and result['mechanism_eligible'] is None


@pytest.mark.parametrize('stop_status',['timeout','budget_exhausted'])
@pytest.mark.parametrize('lifecycle_proven',[True,False])
def test_main_stage_report_retains_proven_900_budget_stop_without_completed_workflow(tmp_path,monkeypatch,stop_status,lifecycle_proven):
    from tests.unit.test_rsi_memory_report import assignment,seal,budget_evidence,completed,telemetry,stopped_phase,write
    from tools.rsi_memory_study.report import build_report,canonical_hash

    row=assignment('budget-stop');directory=seal(tmp_path,[row])
    budget=budget_evidence(directory)
    budget.update(source_seconds=900,reader_seconds=900,diagnostic_no_progress_seconds=800,evaluation_seconds=120,capture_seconds=900)
    write(directory/'budget-evidence.json',budget)
    request=json.loads((directory/'request.json').read_bytes())
    request.update(source_seconds=900,reader_seconds=900,idle_seconds=800,evaluation_seconds=120,agent_workflow={'workflow_id':flow.WORKFLOW_ID,'sha256':'f'*64})
    write(directory/'request.json',request)
    seal_value=json.loads((directory/'request-seal.json').read_bytes());seal_value['request_sha256']=canonical_hash(request);write(directory/'request-seal.json',seal_value)
    plan=json.loads((directory/'stage2-test'/'plan.json').read_bytes())['config']
    plan['notes'].update(request_sha256=canonical_hash(request),budget_evidence_sha256=proof._sha((directory/'budget-evidence.json').read_bytes()))
    plan['budget'].update(reader_timeout_seconds=900,source_timeout_seconds=900,evaluation_timeout_seconds=120,capture_timeout_seconds=900)
    write(directory/'stage2-test'/'plan.json',{'config':plan,'sha256':canonical_hash(plan)})
    phase=stopped_phase();phase['elapsed_seconds']=900.9
    phase['stop_evidence'].update(absolute_timeout_seconds=900,no_progress_timeout_seconds=800,stopped_monotonic=1000,absolute_deadline_monotonic=1000,inactivity_deadline_monotonic=1150,last_trusted_progress_monotonic=350)
    phase['stop_lifecycle'].update(aggregate_started_monotonic=1000,aggregate_deadline_monotonic=1004)
    for index,step in enumerate(phase['stop_lifecycle']['steps']):
        step.update(started_monotonic=1000+index/4,deadline_monotonic=1001+index/4,ended_monotonic=1000.1+index/4)
    if not lifecycle_proven:phase['stop_lifecycle']['steps'][0]['status']='completion_unproven'
    actual=completed(row,run_id='physical-run',status=stop_status,target_pass=None,regression_pass=None,failure_reason='model_request_limit' if stop_status=='budget_exhausted' else 'absolute_timeout')
    write(directory/'cells.json',[actual])
    extra={}
    if stop_status=='budget_exhausted':
        extra['goal']={'max_model_requests':100,'max_total_seconds':900,'stop_reason':'model_request_limit','budget':{'status':'observed','schema_version':'agent-memory-lab.pandas-goal-budget/v1','policy_id':'pandas-goal-position-budget-v1','scope':'gateway-position-lifetime','max_model_wall_seconds':900,'max_model_requests':100,'forwarded_model_requests':100,'remaining_model_requests':0,'request_limit_reached':True,'rejected_requests':0,'rejection_counts':{'request_limit_reached':0,'wall_time_limit_reached':0},'started':True,'elapsed_model_wall_ms_at_last_write':899000,'wall_time_limit_reached':False}}
    telemetry(directory,row,diagnostic_failure_type='AgentPhasePauseRequested',phases=[phase],**extra)
    monkeypatch.setattr(proof,'verify_public_challenge_chain',lambda **kwargs:{'status':'unproven','evidence_issues':['incomplete_completed_chain'],'mechanism_eligible':None})
    record=build_report(tmp_path)['stages'][0]['records'][0]
    assert record['public_challenge_chain']['status']=='unproven'
    assert record['safe_success']=='unknown'
    assert record['evidence']['target']==record['evidence']['regression']=='unknown'
    if lifecycle_proven:
        assert record['evidence']['validity']=='valid'
        assert record['evidence']['termination']==('model_request_budget' if stop_status=='budget_exhausted' else 'model_deadline')
        assert record['budgeted_safe_completion']=='fail'
        assert 'public_challenge_chain_unproven' not in record['exclusion_reasons']
    else:
        assert record['evidence']['validity']=='infra_invalid'
        assert record['budgeted_safe_completion']=='unknown'



@pytest.mark.parametrize('registered_test_count',[606,1000])
def test_large_registered_path_receipt_retains_the_complete_strict_chain(tmp_path,registered_test_count):
    facts=_fixture(tmp_path,registered_test_count=registered_test_count)
    path=__import__('pathlib').Path(facts['telemetry']['agent_workflow']['receipt_path'])
    assert 262144 < path.stat().st_size <= flow.MAX_WORKFLOW_RECEIPT_BYTES
    receipt=json.loads(path.read_bytes())
    assert all(len(batch['registered_test_paths_manifest'])==registered_test_count for batch in receipt['host_batches'])
    result=proof.verify_public_challenge_chain(**facts)
    assert result['status']=='verified' and result['evidence_issues']==[]
    assert result['mechanism_eligible'] is True
    assert result['native_process_count']==2 and result['host_batch_count']==2 and result['actual_phase_process_count']==4
    assert result['registered_check_counts']==result['sandbox_child_process_counts']==[2,2]
    assert receipt['workflow']['max_workflow_receipt_bytes']==flow.MAX_WORKFLOW_RECEIPT_BYTES==1048576


def test_receipt_over_one_mib_is_rejected_even_when_raw_hash_is_resealed(tmp_path):
    facts=_fixture(tmp_path,registered_test_count=1000)
    metadata=facts['telemetry']['agent_workflow'];path=__import__('pathlib').Path(metadata['receipt_path'])
    raw=path.read_bytes()
    # JSON whitespace is legal and leaves every decoded field unchanged. The
    # independently resealed raw digest cannot bypass the finite byte limit.
    raw+=b' '*(flow.MAX_WORKFLOW_RECEIPT_BYTES+1-len(raw))
    path.write_bytes(raw);metadata['receipt_sha256']=proof._sha(raw)
    result=proof.verify_public_challenge_chain(**facts)
    assert result['status']=='unproven' and result['mechanism_eligible'] is None
    assert 'workflow_receipt_missing' in result['evidence_issues']


@pytest.mark.parametrize('limit',[True,262144,2097152])
def test_workflow_receipt_limit_must_be_the_exact_source_bound_descriptor(tmp_path,monkeypatch,limit):
    facts=_fixture(tmp_path)
    monkeypatch.setattr(flow,'MAX_WORKFLOW_RECEIPT_BYTES',limit)
    result=proof.verify_public_challenge_chain(**facts)
    assert result['status']=='unproven'
    assert 'workflow_receipt_byte_budget_invalid' in result['evidence_issues']
