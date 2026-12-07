"""Isolation and admission checks for the controlled replay."""
import json
from types import SimpleNamespace
import pytest
from agent_memory_lab.experiment_orchestrator import pandas_accumulation_run as run
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import PublicMemoryQuery

def test_only_verified_sources_can_be_exported(tmp_path):
    (tmp_path/'work').mkdir()
    for name,data in [('result.json',{'source_gate_passed':False}),('work/telemetry.json',{}),('work/probe-binding.json',{})]:
        (tmp_path/name).write_text(json.dumps(data))
    with pytest.raises(AssertionError):run.source_evidence(tmp_path,'large-test-info')

def test_reader_high_writer_low_and_one_target_submission():
    p=run.plan()
    assert p.source_effort==p.reader_effort=='high'
    assert p.writer_effort=='low' and p.source_max_attempts==1
    assert p.total_wall_seconds==1800

def test_checkpoint_freezes_all_selections_before_any_probe(monkeypatch,tmp_path):
    monkeypatch.setattr(run,'OUT',tmp_path)
    query=PublicMemoryQuery('pandas',run.UPSTREAM,(),('GroupBy',),('groupby',))
    (tmp_path/'query.json').write_text(json.dumps(run.asdict(query)))
    banks={a:SimpleNamespace(arm=a) for a in ['none','fixed']};events=[]
    def freeze(bank,q,token_count):
        events.append(('freeze',bank.arm));return None,{'arm':bank.arm,'body_sha256':None}
    monkeypatch.setattr(run,'freeze_selection',freeze)
    campaign=object.__new__(run.Campaign)
    campaign.solve=lambda identity,task,selection:events.append(('solve',identity))
    campaign.checkpoint('c0',banks,('none','fixed'))
    assert events==[('freeze','none'),('freeze','fixed'),('solve','c0-none'),('solve','c0-fixed')]
    assert (tmp_path/'retrieval/c0/fixed.json').exists()
