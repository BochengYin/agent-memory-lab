"""Regression coverage for complete MED128k inputs and legacy LOW120k defaults.

All Claude interactions use the real driver with a fake transport. No native
CLI, provider, evaluator, image admission or runtime loader is started.
"""
from dataclasses import replace
import hashlib
import json
import shlex
import uuid

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_review_workflow as legacy
from agent_memory_lab.experiment_orchestrator import memory_probe_claude_medium_sequence_workflow as medium
from agent_memory_lab.experiment_orchestrator import memory_probe_claude_sequence_workflow as low
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.models.agent import AgentPhaseRequest,StartCodingTaskSessionRequest,AgentProcessResult
from agent_memory_lab.models.policies import AttemptPolicy
from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from tools.rsi_memory_study import multirepo_audit as audit
from tools.rsi_memory_study.multirepo_inventory import ROOT,repo_spec


def stream(sid):
    events=[{'type':'system','subtype':'init','session_id':sid},
        {'type':'assistant','message':{'content':[{'type':'text','text':'FAKE_FINISHED'}]}},
        {'type':'result','subtype':'success','is_error':False,'session_id':sid,'num_turns':1,
         'usage':{'input_tokens':10,'output_tokens':7,'cache_creation_input_tokens':0,'cache_read_input_tokens':0}}]
    return ''.join(json.dumps(e)+'\n' for e in events)


class Transport(AgentProcessTransport):
    def __init__(self):self.requests=[]
    @property
    def model_request_limit_exhausted(self):return False
    def execute_agent_process(self,request):
        self.requests.append(request)
        return AgentProcessResult(0,stream(request.arguments[-3]),'')


def public_pandas():
    return (ROOT/'benchmarks/coding_agent_memory_continuity/repository_scenarios/featurebench-pandas-large-3/public/coding_tasks/large-test-info.md').read_text()


@pytest.mark.parametrize('size',[120000,120001,125573,128000])
def test_medium_explicit_cap_accepts_complete_sdk_and_effective_input(size):
    sid=str(uuid.uuid4());text='x'*size
    incoming=(*legacy._NATIVE_PREFIX,sid,'--',text)
    obs=medium.claude_medium_sequence_native_observation(incoming,stream(sid))
    assert obs['input_bytes']==size and obs['input_sha256']==hashlib.sha256(text.encode()).hexdigest()
    assert obs==medium.claude_medium_sequence_effective_native_observation((*medium.EFFECTIVE_NATIVE_PREFIX,sid,'--',text),stream(sid))
    assert audit._native(obs) is True
    assert audit._native({**obs,"input_bytes":128001}) is False
    if size>120000:
        with pytest.raises(CodingAgentError):legacy.claude_review_native_observation(incoming,stream(sid))
    else:
        assert legacy.claude_review_native_observation(incoming,stream(sid))['input_bytes']==size


@pytest.mark.parametrize('text',['x'*128001,'é'*64001])
def test_medium_still_rejects_over_bound_bytes_without_truncation(text):
    sid=str(uuid.uuid4())
    with pytest.raises(CodingAgentError):
        medium.claude_medium_sequence_native_observation((*legacy._NATIVE_PREFIX,sid,'--',text),stream(sid))


def test_utf8_exact_boundary_and_legacy_default_are_preserved():
    sid=str(uuid.uuid4())
    text='é'*64000
    assert medium.claude_medium_sequence_native_observation((*legacy._NATIVE_PREFIX,sid,'--',text),stream(sid))['input_bytes']==128000
    assert legacy.MAX_NATIVE_INPUT_BYTES==120000
    assert legacy.workflow_descriptor(legacy.workflow_selection())['max_native_input_bytes']==120000
    assert medium.PARAMETERS=={'effort':'medium','max_tokens':32000,'thinking_type':'adaptive'}
    descriptor=medium.workflow_descriptor(medium.workflow_selection())
    assert descriptor['diagnostic_seconds']==900 and descriptor['evaluation_seconds']==180
    assert descriptor['capture_seconds']==90 and descriptor['max_requests']==300 and descriptor['max_concurrency']==4
    assert descriptor['max_native_input_bytes']==128000
    old_cap_definition={k:v for k,v in descriptor.items() if k!='sha256'}
    old_cap_definition['max_native_input_bytes']=120000
    old_cap_definition['max_requests']=100
    old_cap_definition.pop('rate_requests');old_cap_definition.pop('rate_window_seconds')
    extension=old_cap_definition.pop('formal_repo_scope_extension')
    assert extension['schema']=='rsi-memory-v1.five-repo-scope-extension/v1'
    assert extension['repo_ids']==['pytest','pylint','scikit-learn','matplotlib','astropy']
    assert extension['native_qualification_inherited'] is False
    assert medium._canonical(old_cap_definition)=='86da81fdd68badeeed86221991779d61dfcc23fea0bc2ad9bf9ec76ea6190381'
    assert medium.IMPLEMENTATION_SUFFIX==legacy.IMPLEMENTATION_SUFFIX
    assert medium.REVIEW_SUFFIX==legacy.REVIEW_SUFFIX


@pytest.mark.parametrize('limit',[True,0,120001,128001,999999])
def test_new_helper_does_not_become_an_arbitrary_cap_override(limit):
    sid=str(uuid.uuid4());args=(*legacy._NATIVE_PREFIX,sid,'--','PUBLIC')
    with pytest.raises(CodingAgentError):legacy._native_arguments(args,max_input_bytes=limit)
    with pytest.raises(ValueError):legacy._RoleAgent(None,'P','B','role','suffix',lambda _:None,max_input_bytes=limit)


def test_actual_first_pandas_public_input_runs_both_roles_whole_and_below_measured_arg_limit(tmp_path):
    public=public_pandas();spec=repo_spec('pandas')
    assert len(public.encode())==123241
    wrapper=medium.ClaudeMediumSequenceWorkflowWrapper(medium.workflow_selection(),lambda a:a,
        receipt_path=tmp_path/'receipt.json',repo_spec=spec)
    actor=ClaudeCodeAgent(executable='/usr/local/bin/claude',model='claude-sonnet-4-5',externally_sandboxed=True)
    request=StartCodingTaskSessionRequest('private-cap-run','memory-probe-v1-'+spec.scenario_id+'-'+spec.task_ids[0],spec.task_ids[0],1,public)
    session=wrapper.build(actor,lambda a:a).start_coding_task_session(request)
    transport=Transport();result=session.run_agent_phase(AgentPhaseRequest('private-cap-run-attempt-1',public,AttemptPolicy(1,900)),transport)
    assert result.agent_session_id==session.agent_session_id and len(transport.requests)==2
    sizes=[]
    for native,suffix in zip(transport.requests,(medium.IMPLEMENTATION_SUFFIX,medium.REVIEW_SUFFIX)):
        full=public+medium._repo_base_suffix(spec)+suffix
        assert native.arguments[-1]==full and full.startswith(public)
        sizes.append(len(full.encode()))
        effective=(*medium.EFFECTIVE_NATIVE_PREFIX,*native.arguments[-3:])
        assert len(shlex.join(effective).encode())+1<131072
    assert sizes==[125354,125573]
    # The unchanged legacy RoleAgent default still refuses this full input.
    role=legacy._RoleAgent(actor,public,public+medium._repo_base_suffix(spec),'implementation',medium.IMPLEMENTATION_SUFFIX,lambda _:None)
    with pytest.raises(CodingAgentError):role.start_coding_task_session(request)


def test_legacy_LOW_sequence_keeps_120k_default_after_helper_extension(tmp_path):
    assert low.MAX_NATIVE_INPUT_BYTES==120000
    wrapper=low.ClaudeSequenceWorkflowWrapper(low.workflow_selection(),lambda a:a,receipt_path=tmp_path/'low.json')
    actor=ClaudeCodeAgent(executable='/usr/local/bin/claude',model='claude-sonnet-4-5',externally_sandboxed=True)
    request=StartCodingTaskSessionRequest('legacy-low','memory-probe-synthetic-v2','numeric-related-v1',1,'x'*121000)
    with pytest.raises(CodingAgentError):wrapper.build(actor,lambda a:a).start_coding_task_session(request)


def test_large_MED_source_still_has_one_unchanged_success_capture_continuation(tmp_path):
    public=public_pandas();spec=repo_spec('pandas')
    wrapper=medium.ClaudeMediumSequenceWorkflowWrapper(medium.workflow_selection(),lambda a:a,
        receipt_path=tmp_path/'source.json',repo_spec=spec,capture_enabled=True)
    actor=ClaudeCodeAgent(executable='/usr/local/bin/claude',model='claude-sonnet-4-5',externally_sandboxed=True)
    request=StartCodingTaskSessionRequest('private-cap-source',spec.scenario_id,spec.task_ids[0],1,public)
    session=wrapper.build(actor,lambda a:a).start_coding_task_session(request);transport=Transport()
    session.run_agent_phase(AgentPhaseRequest('private-cap-source-attempt-1',public,AttemptPolicy(1,900)),transport)
    result=session.run_agent_phase(AgentPhaseRequest('private-cap-source-capture',medium._capture_prompt(),AttemptPolicy(1,900)),transport)
    assert len(transport.requests)==3 and '--resume' in transport.requests[-1].arguments
    assert transport.requests[-1].arguments[-1]==medium._capture_prompt()
    assert result.agent_session_id==session.agent_session_id


def test_auditor_accepts_whole_public_request_above_old_120k_and_does_not_truncate(tmp_path,monkeypatch):
    spec=repo_spec('pandas');public=public_pandas()
    path=tmp_path/'benchmarks/coding_agent_memory_continuity/repository_scenarios'/spec.scenario_id/'public/coding_tasks'/('large-test-info.md')
    path.parent.mkdir(parents=True);path.write_text(public)
    output=tmp_path/'run';output.mkdir();(output/'cells.json').write_text('[]')
    row={'arm':'none','task_id':spec.task_ids[0],'scenario_id':spec.scenario_id,'position':1,'cell_id':'private'}
    selection={'bank_before':[],'selected':[],'bank_size_before':0,'body_sha256':None,'body_bytes':0,'proxy_tokens':0,'dropped_for_budget':[]}
    check=lambda _name,value:None if value else (_ for _ in ()).throw(AssertionError(_name))
    monkeypatch.setattr(audit,'ROOT',tmp_path)
    actual,incoming,baseline,cards,body=audit._memory_input(output,row,{'stage':'stage'},selection,spec,check)
    assert actual==incoming==public and cards==() and body==''
    assert baseline==public+medium._repo_base_suffix(spec)
    path.write_text('x'*128001)
    with pytest.raises(ValueError):audit._memory_input(output,row,{'stage':'stage'},selection,spec,check)


def test_independent_MED_phase_projection_handles_long_whole_input_with_typed_checks():
    from tests.unit.test_rsi_claude_medium_sequence_workflow import medium_phase
    from tests.unit.test_rsi_codex_review_phase_projection import ATTEMPT,OUTER,TASK
    phase=medium_phase();rows=[];public=public_pandas();spec=repo_spec('pandas')
    for row,suffix in zip(phase.process_transcript,(medium.IMPLEMENTATION_SUFFIX,medium.REVIEW_SUFFIX)):
        text=public+medium._repo_base_suffix(spec)+suffix
        rows.append(replace(row,arguments=(*medium.EFFECTIVE_NATIVE_PREFIX,*row.arguments[-3:-1],text)))
    phase=replace(phase,process_transcript=tuple(rows))
    result=medium.workflow_phase_projection(phase,attempt_id=ATTEMPT,outer_session_id=OUTER,position_session_id=OUTER,coding_task_id=TASK)
    assert result['status']=='observed'
    assert [r['input_bytes'] for r in result['transcripts']]==[125354,125573]
    assert all(audit._native(r['claude_review_native']) for r in result['transcripts'])
