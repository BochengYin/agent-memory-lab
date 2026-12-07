"""Real source admission/frozen rendering; synthetic native and host metadata."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from tests.unit.test_rsi_source_evidence import source  # noqa: F401
from tests.unit.test_rsi_transferable_source_admission import v2source  # noqa: F401
from tests.unit.test_rsi_workflow_lesson_context import setup_context  # noqa: F401
from tests.unit.test_rsi_public_challenges_report import _fixture as old_fixture, _write
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_lessons_challenge_workflow as flow
from agent_memory_lab.execution import public_checker_challenges as host
from tools.rsi_memory_study import workflow_lesson_context as context_stage
from tools.rsi_memory_study import public_challenges_report as common
from tools.rsi_memory_study import lessons_public_challenges_report as proof

REPO=Path(__file__).resolve().parents[2]


def _fixture(setup_context,state='selected',quality=True):
    _,_,spec,_,source_root,_,_,arguments=setup_context
    project=arguments['project_root'];facts=old_fixture(project,quality=quality)
    directory,stage=facts['directory'],facts['request']['stage'];row=facts['assignment']
    public='Make normalize_path idempotent for nested paths.' if state!='abstained' else 'Change the calendar display color.'
    target=context_stage.safe.PUBLIC_SCENARIO_ROOT/row['scenario_id']/'public/coding_tasks'/(row['task_id']+'.md');target.parent.mkdir(parents=True,exist_ok=True);target.write_text(public)
    helpers=tuple(set(('public_challenges_report.py','report.py','profiles.py','diagnostics.py',*proof.EXTRA_HELPERS)))
    for name in helpers:
        raw=(REPO/'tools/rsi_memory_study'/name).read_bytes();(directory/name).write_bytes(raw);facts['seal']['execution_helpers'][name]=common._sha(raw)
    modules=tuple(set((*proof.EXTRA_MODULES,'experiment_orchestrator/memory_probe_codex_challenge_workflow.py','execution/public_checker_challenges.py','execution/test_first_host_witness.py','implementations/execution/production_docker.py')))
    files={}
    for relative in modules:
        path=directory/stage/'implementation-source'/relative;path.parent.mkdir(parents=True,exist_ok=True);raw=(REPO/'src/agent_memory_lab'/relative).read_bytes();path.write_bytes(raw);files[relative]=common._sha(raw)
    _write(directory/stage/'implementation.json',{'schema_version':'memory-probe-local-implementation-v1','source_archive':'implementation-source','files':files})
    descriptor=directory/'discovery-descriptor.json';descriptor.write_bytes((source_root/'discovery.json').read_bytes())
    assigned={'mode':'none'} if state=='none' else spec
    dto,ref=context_stage.freeze_workflow_lesson_context(directory,row,assigned,project_root=project,declared_edges_path=descriptor,expected_descriptor_sha256=common._sha(descriptor.read_bytes()),encode=proof._encode,tokenizer_id=proof.TOKENIZER_ID)
    index={'schema':'rsi-memory-v1.workflow-context-index/v1','workflow_id':flow.WORKFLOW_ID,'context_config':assigned,'cells':{row['cell_id']:ref},'discovery_descriptor_sha256':common._sha(descriptor.read_bytes()),'legacy_memory_assigned':False}
    facts['plan']['notes']['workflow_context_index_sha256']=_write(directory/'workflow-context-index.json',index)
    request=facts['request'];request['agent_workflow']=flow.workflow_selection();request['workflow_context']=assigned
    facts['seal']['request_sha256']=facts['plan']['notes']['request_sha256']=common._canonical(request)
    configured=flow.workflow_descriptor(flow.workflow_selection());facts['plan']['notes']['agent_workflow']=configured
    facts['plan']['notes']['agent_workflow_descriptor_sha256']=_write(directory/'agent-workflow.json',{'configured':configured,'application_status':'configured_only_not_application_proof'})
    metadata=facts['telemetry']['agent_workflow'];receipt=metadata['observed_receipt'];receipt.update(schema=flow.RECEIPT_SCHEMA,workflow=configured,original_input_sha256=common._sha(public),original_input_bytes=len(public.encode()),common_base_input_sha256=common._sha(flow.common_base_input(public)),common_base_input_bytes=len(flow.common_base_input(public).encode()),baseline_input_sha256=common._sha(flow.compose_baseline(public,dto)),baseline_input_bytes=len(flow.compose_baseline(public,dto).encode()),workflow_context=dto.metadata())
    metadata['configured']=configured
    base=flow.compose_baseline(public,dto);report=host.PublicCheckerChallengeResult(receipt['host_batches'][0]).public_report;context=flow.HOST_CONTEXT_PREFIX+report+flow.HOST_CONTEXT_SUFFIX
    diagpath=directory/stage/'diagnostics'/'cell.json';diagnostics=json.loads(diagpath.read_bytes());rows=facts['telemetry']['phases'][0]['workflow_shared_phase']['transcripts']
    for index,suffix in enumerate((flow.AUTHOR_SUFFIX,flow.IMPLEMENTER_SUFFIX+context)):
        pairing=receipt['stages'][index]['input_pairing'];text=base+suffix;digest=common._sha(text);size=len(text.encode())
        pairing.update(baseline_input_sha256=common._sha(base),baseline_input_bytes=len(base.encode()),suffix_sha256=common._sha(suffix),suffix_bytes=len(suffix.encode()),session_start_input_sha256=digest,session_start_input_bytes=size,initial_phase_input_sha256=digest,initial_phase_input_bytes=size)
        receipt['stages'][index]['native_process'].update(input_sha256=digest,input_bytes=size);rows[index*2].update(input_sha256=digest,input_bytes=size)
        diagnostics['processes'][index]['codex_public_native_argument'].update(input_sha256=digest,input_bytes=size)
    _write(diagpath,diagnostics)
    metadata['receipt_sha256']=_write(Path(metadata['receipt_path']),receipt)
    facts['telemetry']['delivery']={'status':'not_assigned','assigned':False,'exposed':False,'memory_sha256':None}
    return facts


def _sync(facts):
    metadata=facts['telemetry']['agent_workflow'];metadata['receipt_sha256']=_write(Path(metadata['receipt_path']),metadata['observed_receipt'])


@pytest.mark.parametrize('state',['selected','none','abstained'])
@pytest.mark.parametrize('quality',[True,False])
def test_new_source_context_chain_recomputes_both_inputs_and_keeps_legacy_none(setup_context,state,quality):
    facts=_fixture(setup_context,state,quality)
    result=proof.verify_lessons_public_challenge_chain(**facts)
    assert result['evidence_issues']==[]
    assert result['status']=='verified' and result['mechanism_eligible'] is True
    observation=result['workflow_context_observation']
    assert observation['status']=='verified'
    assert observation['native_argument_inclusion'] is (state=='selected')
    assert observation['assigned'] is (state!='none')
    assert observation['model_application']==observation['model_attention']=='unknown'
    assert observation['provider_user_message_observation']=='not_observed'
    assert observation['legacy_memory_assigned'] is observation['historical_memory_exposure'] is False
    assert len(observation['actual_native_argument_sha256s'])==2
    assert result['target_pass'] is quality
    if state=='abstained':assert observation['bank_sha256'] and observation['source_admission_sha256'] and observation['context_bytes']==0


@pytest.mark.parametrize('tamper,issue',[
    ('body','workflow_context_file_hash_invalid'),('manifest','workflow_context_manifest_invalid'),
    ('source_admission','workflow_source_admission_invalid'),('render','workflow_source_render_recomputation_invalid'),
    ('native','workflow_context_complete_native_input_invalid'),('commonbase','workflow_context_receipt_join_invalid'),
    ('context_metadata','workflow_context_receipt_join_invalid'),('legacy_exposure','workflow_context_legacy_exposure_conflated'),
    ('helper_archive','workflow_helper_hash_invalid'),('dto_archive','workflow_archive_hash_invalid'),
    ('source_raw','workflow_source_card_archive_invalid'),
])
def test_resealed_cross_layer_tampering_does_not_promote_source_context(setup_context,tamper,issue):
    facts=_fixture(setup_context);directory=facts['directory'];metadata=facts['telemetry']['agent_workflow'];receipt=metadata['observed_receipt'];prefix=directory/'workflow-contexts'/'cell';manifest=json.loads((prefix/'manifest.json').read_bytes())
    if tamper=='body':(prefix/'body.txt').write_text('forged source lesson')
    elif tamper=='manifest':manifest['actual_arm']='matched';_write(prefix/'manifest.json',manifest)
    elif tamper in ('source_admission','render'):
        name='source-admissions.json' if tamper=='source_admission' else 'render.json';value=json.loads((prefix/name).read_bytes())
        if tamper=='source_admission':value['cards'][0]['source_cleanup_proven']=False
        else:value['selected_memory_ids']=[]
        manifest['files'][name]=_write(prefix/name,value);_write(prefix/'manifest.json',manifest)
        index=json.loads((directory/'workflow-context-index.json').read_bytes());index['cells']['cell']['sha256']=common._sha((prefix/'manifest.json').read_bytes());facts['plan']['notes']['workflow_context_index_sha256']=_write(directory/'workflow-context-index.json',index)
    elif tamper=='native':facts['telemetry']['phases'][0]['workflow_shared_phase']['transcripts'][2]['input_sha256']='0'*64
    elif tamper=='commonbase':receipt['common_base_input_sha256']='0'*64
    elif tamper=='context_metadata':receipt['workflow_context']['context_sha256']='0'*64
    elif tamper=='legacy_exposure':facts['telemetry']['delivery']['exposed']=True
    elif tamper=='helper_archive':(directory/'workflow_lesson_context.py').write_text('# changed')
    elif tamper=='dto_archive':(directory/facts['request']['stage']/'implementation-source'/'experiment_orchestrator/memory_probe_workflow_lesson_context.py').write_text('# changed')
    elif tamper=='source_raw':
        spec=facts['request']['workflow_context']['cards'][0];(facts['root']/spec['root']/spec['relative_path']).write_text('{}')
    _sync(facts)
    result=proof.verify_lessons_public_challenge_chain(**facts)
    assert result['status']=='unproven' and result['mechanism_eligible'] is None
    assert issue in result['evidence_issues']


def test_report_uses_archived_definitions_when_live_workflow_constants_change(setup_context,monkeypatch):
    facts=_fixture(setup_context)
    monkeypatch.setattr(flow,'AUTHOR_SUFFIX','A later source revision changes this constant.')
    monkeypatch.setattr(context_stage.context,'CONTEXT_PREFIX','A later frame revision.')
    result=proof.verify_lessons_public_challenge_chain(**facts)
    assert result['status']=='verified' and result['evidence_issues']==[]


@pytest.mark.parametrize('bad',[None,{},[],True])
def test_missing_new_context_evidence_remains_unknown_without_raising(tmp_path,bad):
    result=proof.verify_lessons_public_challenge_chain(assignment=bad,actual=bad,telemetry=bad,directory=tmp_path,root=tmp_path,seal=bad,variant=bad,request=bad,plan=bad)
    assert result['status']=='unproven' and result['evidence_issues'] and result['mechanism_eligible'] is None



def test_historical_report_does_not_call_current_runtime_context_guard_or_renderer(setup_context,monkeypatch):
    facts=_fixture(setup_context)
    def current_revision(*args,**kwargs):raise AssertionError('current runtime implementation must not authorize archived context')
    monkeypatch.setattr(context_stage,'require_workflow_lesson_context',current_revision)
    monkeypatch.setattr(context_stage.transferable_lessons,'render_transferable_lessons',current_revision)
    monkeypatch.setattr(host,'PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256','0'*64)
    result=proof.verify_lessons_public_challenge_chain(**facts)
    assert result['status']=='verified' and result['evidence_issues']==[]


@pytest.mark.parametrize('text',['invalid Python {{{','def context_definition():\n    pass\n'])
def test_malformed_archived_definitions_fail_closed_without_execution(setup_context,text):
    facts=_fixture(setup_context)
    path=facts['directory']/facts['request']['stage']/'implementation-source'/'experiment_orchestrator/memory_probe_workflow_lesson_context.py'
    path.write_text(text)
    result=proof.verify_lessons_public_challenge_chain(**facts)
    assert result['status']=='unproven' and result['evidence_issues']


@pytest.mark.parametrize('raw_started',[True,False])
def test_main_report_dispatches_new_context_proof_and_preserves_raw_quality(tmp_path,monkeypatch,raw_started):
    from tests.unit.test_rsi_memory_report import assignment,seal,completed,telemetry,write
    from tools.rsi_memory_study.report import build_report,canonical_hash
    row=assignment('source-context');directory=seal(tmp_path,[row])
    request=json.loads((directory/'request.json').read_bytes());request['agent_workflow']={'workflow_id':flow.WORKFLOW_ID,'sha256':'f'*64};request['workflow_context']={'mode':'none'}
    write(directory/'request.json',request)
    request_seal=json.loads((directory/'request-seal.json').read_bytes());request_seal['request_sha256']=canonical_hash(request);write(directory/'request-seal.json',request_seal)
    plan=json.loads((directory/'stage2-test'/'plan.json').read_bytes())['config'];plan['notes']['request_sha256']=canonical_hash(request);write(directory/'stage2-test'/'plan.json',{'config':plan,'sha256':canonical_hash(plan)})
    if raw_started:
        write(directory/'cells.json',[completed(row,run_id='actual-start')]);telemetry(directory,row)
    calls=[]
    def unproven(**kwargs):
        calls.append(kwargs['assignment']['arm'])
        return {'status':'unproven','evidence_issues':['missing_context_chain'],'mechanism_eligible':None,'workflow_context_observation':{'status':'unproven','model_application':'unknown'}}
    monkeypatch.setattr(proof,'verify_lessons_public_challenge_chain',unproven)
    record=build_report(tmp_path)['stages'][0]['records'][0]
    assert calls==['none'] and record['public_challenge_chain']['status']=='unproven'
    assert record['workflow_context_observation']['model_application']=='unknown'
    assert record['safe_success']=='unknown'
    assert record['evidence']['validity']==('infra_invalid' if raw_started else 'unknown')
    if raw_started:assert record['cell_recorded_target']=='pass'
