"""Observe the real existing before-review host guard; no provider/process calls."""
import json
from pathlib import Path
import pytest
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from tests.unit import test_rsi_codex_medium_sequence_workflow as codex_fixture
from tests.unit import test_rsi_claude_medium_sequence_workflow as claude_fixture

SCHEMA = 'rsi-memory-v1.medium-sequence-request-budget-guard/v1'
SCOPE = 'trusted_host_transport_capacity_before_review; no_per_role_provider_request_count_claim'
FIELDS = {'schema','status','kind','scope','workflow_id','run_id','coding_task_id','task_position',
    'outer_session_id','attempt_id','role','transport_capacity_exhausted','implementation_typed_completed','review_phase_call_count'}


class BudgetTransport(AgentProcessTransport):
    """Synthetic forwarded-request ledger, separate from one native process call."""
    def __init__(self, delegate, *, initial=0, implementation_requests=300, truth=True, fail_role=None):
        self.delegate = delegate
        self.requests = delegate.requests
        self.forwarded = initial
        self.implementation_requests = implementation_requests
        self.truth = truth
        self.fail_role = fail_role

    @property
    def model_request_limit_exhausted(self):
        return self.truth if self.forwarded >= 300 else False

    def execute_agent_process(self, request):
        result = self.delegate.execute_agent_process(request)
        role = len(self.requests)
        self.forwarded += self.implementation_requests if role == 1 else 1
        if self.fail_role == role:
            # Prose deliberately resembles the host error; it cannot create a
            # controller fact or stand in for typed terminal policy evidence.
            raise CodingAgentError('workflow has no shared request capacity for the next role')
        return result


def fixture(provider, tmp_path, monkeypatch):
    if provider == 'codex':
        module = codex_fixture.w
        wrapper = codex_fixture.wrapper(tmp_path, monkeypatch)
        actor = codex_fixture.actor()
        start = codex_fixture.start()
        phase = codex_fixture.phase()
        delegate = codex_fixture.Transport()
    else:
        module = claude_fixture.w
        wrapper = claude_fixture.wrap(tmp_path)
        actor = claude_fixture.actor()
        start = claude_fixture.start()
        phase = claude_fixture.diagnostic()
        delegate = claude_fixture.Transport()
    session = wrapper.build(actor, lambda value: value).start_coding_task_session(start)
    return module, wrapper, session, phase, delegate


@pytest.mark.parametrize('provider',['codex','claude'])
def test_exact300_after_typed_implementation_records_before_review_and_preserves_failure(provider,tmp_path,monkeypatch):
    module,wrapper,session,phase,delegate=fixture(provider,tmp_path,monkeypatch)
    transport=BudgetTransport(delegate)
    with pytest.raises(CodingAgentError):session.run_agent_phase(phase,transport)
    receipt=wrapper.metadata()['observed_receipt'];guard=receipt['request_budget_guard']
    assert set(guard)==FIELDS
    assert guard=={'schema':SCHEMA,'status':'observed','kind':'pre_role_capacity_exhausted','scope':SCOPE,
        'workflow_id':module.WORKFLOW_ID,'run_id':receipt['run_id'],'coding_task_id':receipt['coding_task_id'],
        'task_position':receipt['task_position'],'outer_session_id':receipt['outer_session_id'],
        'attempt_id':phase.attempt_id,'role':'review','transport_capacity_exhausted':True,
        'implementation_typed_completed':True,'review_phase_call_count':0}
    assert transport.forwarded==300 and len(transport.requests)==1
    implementation,review=receipt['stages']
    assert implementation['typed_completed'] is True and implementation['input_pairing']['phase_call_count']==1
    assert implementation['input_pairing']['initial_phase_request_observed'] is True
    assert review['typed_completed'] is False and review['input_pairing']['phase_call_count']==0
    assert review['input_pairing']['initial_phase_request_observed'] is False and 'native_process' not in review
    assert receipt['completed'] is False and receipt['failed'] is True and receipt['formal_phase_call_count']==1
    assert receipt['capture']['phase_call_count']==0
    assert json.loads(wrapper.receipt_path.read_text())['request_budget_guard']==guard
    with pytest.raises(CodingAgentError):session.run_agent_phase(phase,transport)
    assert len(transport.requests)==1
    assert wrapper.metadata()['observed_receipt']['request_budget_guard']==guard


@pytest.mark.parametrize('provider',['codex','claude'])
@pytest.mark.parametrize('damage',['before_implementation','truthy_not_bool','implementation_prose','review_prose','review_pairing_bool'])
def test_wrong_stage_untyped_capacity_or_error_prose_never_create_the_host_guard(provider,damage,tmp_path,monkeypatch):
    _,wrapper,session,phase,delegate=fixture(provider,tmp_path,monkeypatch)
    kwargs={}
    if damage=='before_implementation':kwargs['initial']=300
    elif damage=='truthy_not_bool':kwargs['truth']=1
    elif damage=='implementation_prose':kwargs['fail_role']=1
    elif damage=='review_prose':kwargs.update(implementation_requests=299,fail_role=2)
    else:session.facts['stages'][1]['input_pairing']['phase_call_count']=False
    transport=BudgetTransport(delegate,**kwargs)
    with pytest.raises(CodingAgentError):session.run_agent_phase(phase,transport)
    receipt=wrapper.metadata()['observed_receipt']
    assert 'request_budget_guard' not in receipt and receipt['failed'] is True
    assert receipt['completed'] is False
    assert len(transport.requests)==(0 if damage=='before_implementation' else 2 if damage=='review_prose' else 1)


@pytest.mark.parametrize('provider',['codex','claude'])
def test_capacity_available_before_review_retains_normal_two_role_behavior(provider,tmp_path,monkeypatch):
    _,wrapper,session,phase,delegate=fixture(provider,tmp_path,monkeypatch)
    transport=BudgetTransport(delegate,implementation_requests=299)
    result=session.run_agent_phase(phase,transport)
    receipt=wrapper.metadata()['observed_receipt']
    assert result.agent_session_id==session.agent_session_id and receipt['completed'] is True
    assert 'request_budget_guard' not in receipt and len(transport.requests)==2
    assert transport.forwarded==300 and all(stage['typed_completed'] is True for stage in receipt['stages'])
    for name,module in list(__import__('sys').modules.items()):
        if name.startswith(('agent_memory_lab','tools.rsi_memory_study','tests.unit')) and getattr(module,'__file__',None):
            assert Path(module.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[2])
