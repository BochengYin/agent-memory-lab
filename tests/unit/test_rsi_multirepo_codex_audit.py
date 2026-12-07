"""Local fake public metadata; Codex SDK/effective/thread evidence stays distinct."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as flow
from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import SDK_PREFIX, RESUME_PREFIX, expected_effective_arguments
from tools.rsi_memory_study import multirepo_codex_audit as audit, run_multirepo_codex as runner
from tools.rsi_memory_study.codex_multirepo_images import CodexImageBinding
from test_rsi_multirepo_audit import fixture as inherited_metadata, capture_timeout, stop, set_quality, sync
from test_rsi_memory_sequence import write

STAGING = Path(__file__).resolve().parents[2]
assert Path(audit.__file__).is_relative_to(STAGING) and Path(flow.__file__).is_relative_to(STAGING)


def events(thread):
    return '\n'.join(json.dumps(event) for event in (
        {'type':'thread.started','thread_id':thread},
        {'type':'item.completed','item':{'type':'agent_message','text':'fake completed response'}},
        {'type':'turn.completed','usage':{'input_tokens':100,'cached_input_tokens':40,'output_tokens':10}}))


def fixture(tmp_path, monkeypatch, *, memory=False, capture=False, quality=True):
    f = inherited_metadata(tmp_path, monkeypatch, memory=memory, capture=capture, quality=quality)
    output, row, cell, t, selection, spec = f
    monkeypatch.setattr(audit, 'ROOT', output.parents[2])
    binding = CodexImageBinding('sympy','sha256:'+'e'*64,'fake-codex.lock.json','f'*64,
        spec.image_content_id,spec.solver_lock_sha256,'build.json','a'*64,'qual.json','b'*64,STAGING)
    monkeypatch.setattr(audit,'_binding',lambda seal, _spec:binding)
    monkeypatch.setattr(runner,'require_binding',lambda binding,_spec:binding)
    t['provenance']['agent_image']=binding.image_content_id
    receipt=t['agent_workflow']['observed_receipt'];oldconfig=json.loads((output/'sequence-seal.json').read_text())['config']
    config=runner.configuration(spec,binding);config['assignments']=oldconfig['assignments']
    public='Public normalize_path request café.'
    body=(output/cell['stage']/'exposures/cell.txt').read_text() if memory else ''
    incoming=public+(flow.MEMORY_PREFIX+body if body else '');baseline=incoming+flow._repo_base_suffix(spec)
    receipt.update(schema=flow.RECEIPT_SCHEMA, scenario_id="memory-probe-v1-"+spec.scenario_id+"-"+row["task_id"], workflow=flow.workflow_descriptor(flow.workflow_selection()),
        codex_image_binding=binding.metadata(), public_input_sha256=audit._sha(public),public_input_bytes=len(public.encode()),
        original_input_sha256=audit._sha(incoming),original_input_bytes=len(incoming.encode()),
        baseline_input_sha256=audit._sha(baseline),baseline_input_bytes=len(baseline.encode()))
    shared=t['phases'][0]['workflow_shared_phase'];shared.update(workflow_id=flow.WORKFLOW_ID,provider='codex',raw_provider_output_persisted=False)
    dpath=output/cell['stage']/'diagnostics/cell.json';diagnostics=json.loads(dpath.read_text())
    for i,suffix in enumerate((flow.IMPLEMENTATION_SUFFIX,flow.REVIEW_SUFFIX)):
        full=baseline+suffix;args=(*SDK_PREFIX,'--',full);stdout=events('thread-'+str(i))
        observed=flow.codex_medium_sequence_native_observation(args,stdout)
        stage=receipt['stages'][i];native=stage['native_process'];pair=stage['input_pairing']
        pair.update(suffix_sha256=audit._sha(suffix),suffix_bytes=len(suffix.encode()),baseline_input_sha256=audit._sha(baseline),baseline_input_bytes=len(baseline.encode()),
            session_start_input_sha256=audit._sha(full),initial_phase_input_sha256=audit._sha(full),
            session_start_input_bytes=len(full.encode()),initial_phase_input_bytes=len(full.encode()))
        native.pop('claude_review_native',None);native.update(input_sha256=audit._sha(full),input_bytes=len(full.encode()),
            codex_medium_sequence_native=observed,native_argument=flow.codex_medium_sequence_native_argument_observation(args,layer='sdk'))
        shared['transcripts'][i].pop('claude_review_native',None)
        shared['transcripts'][i].update(input_sha256=audit._sha(full),input_bytes=len(full.encode()),
            stdout_sha256=observed['stream_sha256'],stdout_bytes=observed['stream_bytes'],codex_medium_sequence_native=deepcopy(observed),
            native_argument=flow.codex_medium_sequence_native_argument_observation(expected_effective_arguments(full),layer='effective'))
        process=diagnostics['processes'][i];process.pop('claude_public_native_argument',None)
        process.update(codex_medium_sequence_native=deepcopy(observed),codex_medium_sequence_native_argument=deepcopy(native['native_argument']),stdout_sha256=observed['stream_sha256'],stdout_bytes=observed['stream_bytes'],
            codex_public_native_argument={'input_sha256':audit._sha(full),'input_bytes':len(full.encode())})
    for phase in t['phases']:
        if 'gateway_runtime' in phase:
            phase['gateway_runtime'].update(requested_model_id='gpt-6.1-sol',resolved_model_id='gpt-6.1-sol',parameters=dict(audit.PARAMETERS))
    if capture and quality:
        phase=t['phases'][2];phase['capture_evidence']['reasoning_effort']='medium'
        cap=receipt['capture'];prompt=flow._capture_prompt();args=(*RESUME_PREFIX,'thread-1','--',prompt)
        observed=flow.codex_medium_sequence_capture_native_observation(args,events('thread-1'))
        cap['native_process'].pop('claude_medium_sequence_capture_native',None)
        cap['native_process'].update(codex_medium_sequence_capture_native=observed,
            native_argument=flow.codex_medium_sequence_capture_native_argument_observation(args,layer='sdk'))
        effective=flow.codex_medium_sequence_capture_native_argument_observation(expected_effective_arguments(prompt,capture_thread_id='thread-1'),layer='effective')
        projected=deepcopy(shared);projected.update(schema='rsi-memory-v1.codex-medium-sequence-capture-phase/v1',
            attempt_id=cap['capture_id'],grant_id=cap['capture_id']+':grant',resolved_agent_phase_timeout_seconds=900,
            agent_started_monotonic=1100.,agent_ended_monotonic=1102.,agent_deadline_monotonic=2000.,raw_provider_output_persisted=False,
            close_started_monotonic=1102.,close_ended_monotonic=1102.5,close_deadline_monotonic=1132.,
            capture_supervisor_absolute_timeout_seconds=90,capture_transport_ceiling_scope='original900_attempt_policy; hard90_from_typed_supervisor',
            transcripts=[{'sequence_number':1,'exit_code':0,'input_sha256':observed['input_sha256'],'input_bytes':observed['input_bytes'],
                'stdout_sha256':observed['stream_sha256'],'stdout_bytes':observed['stream_bytes'],
                'started_monotonic':1100.,'ended_monotonic':1102.,'remaining_parent_seconds_at_start':900.,'lifecycle_proven':True,
                'codex_medium_sequence_capture_native':deepcopy(observed),'native_argument':effective}])
        phase['codex_medium_sequence_capture_phase']=projected
        phase['capture_operation_timing']={'schema':'rsi-memory-v1.codex-medium-sequence-capture-operation/v1','status':'observed','phase':'capture',
            'capture_id':cap['capture_id'],'source_attempt_id':t['attempts'][0]['attempt_id'],
            'source_feedback_id':'validated-success:'+t['attempts'][0]['evaluation_id'],'agent_session_id':t['session_id'],
            'clock_domain_id':'learning-operation-supervisor-monotonic','started_monotonic':1099.,'completed_monotonic':1103.,
            'deadline_monotonic':1189.,'absolute_timeout_seconds':90,
            'scope':'typed_outer_supervisor90; transport_attempt_policy_ceiling_reported_separately'}
        diagnostics['processes'][2].update(codex_medium_sequence_capture_native=deepcopy(observed),codex_medium_sequence_capture_native_argument=deepcopy(cap['native_process']['native_argument']),stdout_sha256=observed['stream_sha256'],stdout_bytes=observed['stream_bytes'])
    t['agent_workflow']['configured']=receipt['workflow']
    ppath=output/cell['stage']/'plan.json';plan=json.loads(ppath.read_text())['config']
    plan['image']=binding.image_content_id;plan['budget'].update(agent_id='codex',reader_effort='medium',source_effort='medium',writer_effort='medium')
    plan['notes']['sequence_config_sha256']=audit._canonical(config);write(ppath,{'config':plan})
    seal=json.loads((output/'sequence-seal.json').read_text());seal.update(config=config,config_sha256=audit._canonical(config));write(output/'sequence-seal.json',seal)
    cells=json.loads((output/'cells.json').read_text())
    for source in cells[:-1]: source.update(memory_admitted=True,sequence_audit={**source['sequence_audit'],'schema':audit.SCHEMA})
    write(output/'cells.json',cells[:-1]+[cell]);write(dpath,diagnostics);sync(f)
    return f


@pytest.mark.parametrize('memory,capture',[(False,False),(True,False),(False,True),(True,True)])
def test_complete_independent_codex_evidence(tmp_path,monkeypatch,memory,capture):
    f=fixture(tmp_path,monkeypatch,memory=memory,capture=capture)
    proof=audit.audit_cell(*f)
    assert proof['proof_valid'] and proof['target_success'],proof
    assert proof['capture_admitted'] is capture,proof


def test_regression_failure_never_erases_target_credit_or_enters_bank(tmp_path,monkeypatch):
    f=fixture(tmp_path,monkeypatch,capture=True,quality=False);set_quality(f,True,False)
    proof=audit.audit_cell(*f)
    assert proof['proof_valid'] and proof['target_success'] and not proof['joint_success'] and not proof['capture_admitted'],proof


@pytest.mark.parametrize('damage',['claude_wire','low_wire','missing_wire_param','claude_native','sdk_input','effective_thread','usage_missing','old_client','cleanup','parentcap','sdkargv','effectiveargv','rawoutput'])
def test_wrong_provider_identity_or_missing_actual_evidence_rejected(tmp_path,monkeypatch,damage):
    f=fixture(tmp_path,monkeypatch);output,row,cell,t,selection,spec=f
    r=t['agent_workflow']['observed_receipt'];shared=t['phases'][0]['workflow_shared_phase']
    if damage=='claude_wire':t['phases'][0]['gateway_runtime'].update(requested_model_id='claude-sonnet-5',resolved_model_id='claude-sonnet-5')
    if damage=='low_wire':t['phases'][0]['gateway_runtime']['parameters']['reasoning_effort']='low'
    if damage=='missing_wire_param':t['phases'][0]['gateway_runtime']['parameters'].pop('reasoning_context')
    if damage=='claude_native':r['stages'][0]['native_process']['codex_medium_sequence_native']['schema']='rsi-memory-v1.claude-medium-sequence-native/v1'
    if damage=='sdk_input':r['stages'][0]['native_process']['native_argument']['input_sha256']='0'*64
    if damage=='effective_thread':shared['transcripts'][1]['codex_medium_sequence_native']['native_thread_sha256']='0'*64
    if damage=='usage_missing':r['stages'][0]['native_process']['codex_medium_sequence_native'].pop('result_cached_input_tokens')
    if damage=='old_client':
        p=output/'sequence-seal.json';seal=json.loads(p.read_text());seal['config']['native_client_id']='codex01591-memory-v2';seal['config_sha256']=audit._canonical(seal['config']);write(p,seal)
    if damage=='cleanup':t['cleanup_proven']=False
    if damage=='parentcap':shared['max_provider_requests_per_attempt']=20
    if damage=='sdkargv':r['stages'][0]['native_process']['native_argument']['argv_sha256']='0'*64
    if damage=='effectiveargv':shared['transcripts'][0]['native_argument']['argv_sha256']='0'*64
    if damage=='rawoutput':shared['raw_provider_output_persisted']=True
    sync(f);proof=audit.audit_cell(*f)
    assert not proof['proof_valid'] and not proof['target_success'] and proof['target_pass'] is True,proof


@pytest.mark.parametrize('damage',['missing','thread','argument','wire','readonly','deadline','transport90','noouter','outer900','outerforeign','outerlate','outerbeforetransport','closelate','transportscope'])
def test_capture_requires_sdk_effective_review_thread_and_readonly_medium90(tmp_path,monkeypatch,damage):
    f=fixture(tmp_path,monkeypatch,capture=True);phase=f[3]['phases'][2]
    if damage=='missing':phase.pop('codex_medium_sequence_capture_phase')
    if damage=='thread':phase['codex_medium_sequence_capture_phase']['transcripts'][0]['codex_medium_sequence_capture_native']['native_thread_sha256']='0'*64
    if damage=='argument':phase['codex_medium_sequence_capture_phase']['transcripts'][0]['native_argument']['layer']='sdk'
    if damage=='wire':phase['gateway_runtime']['parameters']['reasoning_effort']='low'
    if damage=='readonly':phase['capture_evidence']['candidate_write_capability_absent_throughout']=False
    if damage=='deadline':phase['codex_medium_sequence_capture_phase']['agent_deadline_monotonic']+=1
    if damage=='transport90':
        projected=phase['codex_medium_sequence_capture_phase'];projected['resolved_agent_phase_timeout_seconds']=90;projected['agent_deadline_monotonic']=1190.
    if damage=='noouter':phase.pop('capture_operation_timing')
    if damage=='outer900':phase['capture_operation_timing']['deadline_monotonic']+=810
    if damage=='outerforeign':phase['capture_operation_timing']['capture_id']='foreign'
    if damage=='outerlate':phase['capture_operation_timing']['completed_monotonic']=1190.
    if damage=='outerbeforetransport':phase['capture_operation_timing']['completed_monotonic']=1101.
    if damage=='closelate':phase['codex_medium_sequence_capture_phase']['close_ended_monotonic']=1104.
    if damage=='transportscope':phase['codex_medium_sequence_capture_phase']['capture_transport_ceiling_scope']='90_second_transport_lease'
    proof=audit.audit_cell(*f)
    assert not proof['capture_admitted'] and proof['target_pass'] is True,proof


@pytest.mark.parametrize('damage',[None,'future','foreign','none_leak','close'])
def test_solver_timeout_keeps_unknown_and_full_bank_causality(tmp_path,monkeypatch,damage):
    f=fixture(tmp_path,monkeypatch,memory=True);stop(f)
    if damage=='future':f[4]['bank_before'][0]['source_position']=2
    if damage=='foreign':f[4]['bank_before'][0]['source_scenario_id']='foreign'
    if damage=='none_leak':f[1]['arm']=f[2]['arm']='none'
    if damage=='close':f[3]['phases'][0]['stop_lifecycle']['steps'][-1]['status']='operation_failed'
    proof=audit.audit_cell(*f)
    assert proof['proof_valid'] is (damage is None),proof
    assert not proof['target_success'] and proof['target_pass'] is None and not proof['capture_admitted']


@pytest.mark.parametrize('damage',[None,'missingstop','cleanup','earlyclose'])
def test_postformal_capture_timeout_preserves_results_but_no_card(tmp_path,monkeypatch,damage):
    f=fixture(tmp_path,monkeypatch,capture=True);capture_timeout(f)
    if damage=='missingstop':f[3]['phases'][2].pop('operation_stop')
    if damage=='cleanup':f[3]['cleanup_proven']=False
    if damage=='earlyclose':f[3]['phases'][2]['operation_stop']['lifecycle']['aggregate_started_monotonic']-=1
    sync(f);proof=audit.audit_cell(*f)
    assert proof['proof_valid'] is (damage is None),proof
    assert proof['target_success'] is (damage is None) and proof['target_pass'] is proof['regression_pass'] is True
    assert not proof['capture_admitted']


@pytest.mark.parametrize('damage',[None,'sameouter','samethread','missingcell','reportedtarget','banksha','bankcardsha'])
def test_full_close_replays_cover_bank_and_cross_cell_freshness(tmp_path,monkeypatch,damage):
    import uuid
    from tools.rsi_memory_study.multirepo_inventory import qualification_spec
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import write_transferable_memory_card
    from test_rsi_memory_sequence import card
    spec=qualification_spec();rows=runner.assignments(spec);output=tmp_path/'close';output.mkdir()
    cells=[];reports=[];entries=[];first_outer=str(uuid.uuid4());first_thread='a'*64
    for i,assignment in enumerate(rows):
        proof={'schema':audit.SCHEMA,'proof_valid':True,'formal_evidence_valid':True,'target_pass':True,'regression_pass':True,
            'target_success':True,'joint_success':True,'capture_admitted':i==0}
        cell={**assignment,'stage':'stage','run_id':'run-'+str(i),'sequence_audit':proof,'memory_admitted':i==0,'memory_file':'card.json'if i==0 else None}
        cells.append(cell);reports.append({**cell,**{k:proof[k]for k in ('formal_evidence_valid','target_pass','regression_pass','target_success','joint_success')}})
        outer=first_outer if i==0 or damage=='sameouter' else str(uuid.uuid4())
        threads=[first_thread if i==0 and n==0 or damage=='samethread' else audit._sha(str(i)+'-'+str(n)) for n in range(2)]
        write(output/'stage/work'/assignment['cell_id']/'telemetry.json',{'session_id':outer,'agent_workflow':{'observed_receipt':{'stages':[{'native_process':{'codex_medium_sequence_native':{'native_thread_sha256':v}}}for v in threads]}}})
        write(output/'stage/selections'/(assignment['cell_id']+'.json'),{})
    c=card(rows[0]['task_id'],'admitted-source');write_transferable_memory_card(output,'card.json',c)
    entries=[{'memory_id':c.memory_id,'sha256':c.content_sha256,'source_cell_id':rows[0]['cell_id'],
        'source_scenario_id':spec.scenario_id,'source_task_id':rows[0]['task_id'],'source_position':1,'source_run_id':'run-0','memory_file':'card.json'}]
    if damage=='bankcardsha':entries[0]['sha256']='0'*64
    if damage=='missingcell':cells.pop()
    if damage=='reportedtarget':reports[1]['target_pass']=False
    csha=write(output/'cells.json',cells);bsha=write(output/'bank.json',{'repo_spec':spec.metadata(),'arm':'memory','entries':entries})
    write(output/'sequence-closed.json',{'status':'COMPLETED','completed_cells':3,'expected_cells':3,'cells_sha256':csha,'bank_sha256':'0'*64 if damage=='banksha'else bsha})
    monkeypatch.setattr(audit,'_frozen_checks',lambda *args:({'config':{'assignments':rows}},{'fake_source_checks':True}))
    monkeypatch.setattr(audit,'audit_cell',lambda output,assignment,source,*args:deepcopy(source['sequence_audit']))
    result=audit.audit_sequence(output,rows,reports,spec)
    assert result['proof_valid'] is (damage is None),result


@pytest.mark.parametrize('scenario',['canonical','projection','foreign'])
def test_receipt_canonical_or_exact_projected_scenario_only(tmp_path,monkeypatch,scenario):
    f=fixture(tmp_path,monkeypatch);receipt=f[3]['agent_workflow']['observed_receipt']
    if scenario=='canonical':receipt['scenario_id']=f[5].scenario_id
    if scenario=='foreign':receipt['scenario_id']='foreign-scenario'
    sync(f);got=audit.audit_cell(*f)
    assert got['proof_valid'] is (scenario!='foreign'),got


def test_auditor_consumes_actual_typed_capture_producer_with_transport900_outer90():
    from test_rsi_codex_medium_sequence_projection import typed,operation,ATTEMPT,OUTER,TASK
    actual=typed(True);op=operation()
    projected=flow.capture_phase_projection(actual,attempt_id=ATTEMPT,outer_session_id=OUTER,position_session_id=OUTER,
        coding_task_id=TASK,expected_review_thread_sha256=flow._sha('reviewthread'),operation_result=op)
    assert projected['status']=='observed' and projected['resolved_agent_phase_timeout_seconds']==900
    prompt=flow._capture_prompt()
    sdk_native=flow.codex_medium_sequence_capture_native_observation((*RESUME_PREFIX,'reviewthread','--',prompt),actual.process_transcript[0].stdout)
    phase={'codex_medium_sequence_capture_phase':projected,'capture_operation_timing':flow.capture_operation_timing(op),
        'gateway_runtime':{'content_sha256':projected['model_runtime_observation_content_sha256'],'model_request_count':projected['model_request_count']}}
    telemetry={'session_id':OUTER,'attempts':[{'attempt_id':ATTEMPT+'-source','evaluation_id':'evaluation'}]}
    assert audit._capture_projection(phase,sdk_native,{'capture_id':ATTEMPT},telemetry,{'task_id':TASK})
    phase.pop('capture_operation_timing')
    assert not audit._capture_projection(phase,sdk_native,{'capture_id':ATTEMPT},telemetry,{'task_id':TASK})
