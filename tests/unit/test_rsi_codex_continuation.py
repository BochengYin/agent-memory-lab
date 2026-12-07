"""Synthetic recovery gates; no benchmark assets, models, Docker or credentials."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from tools.rsi_memory_study import codex_continuation as c
from tools.rsi_memory_study import run_multirepo_codex as runner, run_multirepo as claude
from tools.rsi_memory_study import multirepo_inventory as inventory
from test_rsi_multirepo_codex_runner import binding, qfixture
from test_memory_probe_memory_v2 import card
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import write_transferable_memory_card


def test_default_config_keeps_empty_bank_no_resume_and_trial_is_explicit(monkeypatch):
    monkeypatch.setattr(runner, 'require_binding', lambda b, s: b)
    spec = inventory.repo_spec('sympy')
    original = runner.configuration(spec, binding(spec))
    assert 'trial_identity' not in original and 'restored_checkpoint' not in original
    assert original['initial_bank'] == [] and original['historical_cards_allowed'] is False
    tagged = runner.configuration(spec, binding(spec), trial_identity='append001-codex-qtrial')
    assert tagged == {**original, 'trial_identity': 'append001-codex-qtrial'}
    assert claude.configuration(spec, trial_identity='append001-claude-qtrial')['trial_identity'] == 'append001-claude-qtrial'


@pytest.mark.parametrize('identity', ['', 'x/y', '../x', 1, True, 'a'*161])
def test_trial_identity_is_bounded_and_cannot_be_a_path(identity):
    with pytest.raises(ValueError): c.trial_configuration({}, identity)


@pytest.mark.parametrize('repo,qualification', [('qualification',True),('pylint',False),('pytest',False)])
def test_checkpoint_rejected_before_any_evidence_io_for_wrong_scope(monkeypatch,repo,qualification):
    monkeypatch.setattr(c, '_pin', lambda *a: pytest.fail('unauthorized checkpoint read'))
    spec = SimpleNamespace(repo_id=repo, qualification=qualification)
    config = {'schema': 'claude' if repo=='pytest' else runner.SCHEMA}
    with pytest.raises(ValueError): c.load_checkpoint('unused','a'*64,spec=spec,base_configuration=config)


def test_real_qualification_trial_identity_must_match_new_main(tmp_path,monkeypatch):
    proof,config,pins,_ = qfixture(tmp_path,monkeypatch)
    config['trial_identity']='new-trial'
    with pytest.raises(ValueError,match='trial identity'): runner.require_qualification(proof,config,pins)
    seal=json.loads((proof.parent/'sequence-seal.json').read_text());seal['config']['trial_identity']='new-trial'
    (proof.parent/'sequence-seal.json').write_text(json.dumps(seal))
    assert runner.require_qualification(proof,config,pins)['sha256']
    seal['config']['restored_checkpoint']={}
    (proof.parent/'sequence-seal.json').write_text(json.dumps(seal))
    with pytest.raises(ValueError,match='trial identity'): runner.require_qualification(proof,config,pins)


def test_duplicate_and_nonfinite_checkpoint_metadata_rejected():
    for raw in (b'{"a":1,"a":2}', b'{"a":NaN}'):
        with pytest.raises(ValueError): c._json(raw)


def test_pin_reads_exact_buffer_and_rejects_tampering_and_symlinks(tmp_path):
    path=tmp_path/'evidence.json';path.write_bytes(b'{}')
    pin=c._pin(path,tmp_path)
    assert c._verify(pin,tmp_path)==b'{}'
    path.write_bytes(b'{"new":true}')
    with pytest.raises(ValueError): c._verify(pin,tmp_path)
    link=tmp_path/'link';link.symlink_to(path)
    with pytest.raises(ValueError): c._pin(link,tmp_path)


def checkpoint_with_one_card(tmp_path, monkeypatch):
    origin=tmp_path/'origin';origin.mkdir()
    source=card();write_transferable_memory_card(origin,'source.json',source)
    raw=(origin/'source.json').read_bytes()
    entry={'memory_file':'source.json','memory_id':source.memory_id,'sha256':source.content_sha256,
        'source_cell_id':'old-source','source_position':1,'source_task_id':source.source_task_id,
        'source_scenario_id':'scenario','source_run_id':'old-run',
        'origin_card':c._pin(origin/'source.json',tmp_path),'restored_memory_file':'restored-memory/old-source.json'}
    checkpoint=c.RestoredCheckpoint({'path':'checkpoint.json','sha256':'a'*64}, {'restored_cards':[entry]}, {})
    monkeypatch.setattr(c.RestoredCheckpoint,'require_unchanged',lambda self:None)
    original_verify=c._verify
    monkeypatch.setattr(c,'_verify',lambda pin:original_verify(pin,tmp_path))
    return checkpoint,source,raw


def test_restore_copies_opaque_identical_card_without_copying_old_cells(tmp_path,monkeypatch):
    checkpoint,source,raw=checkpoint_with_one_card(tmp_path,monkeypatch)
    output=tmp_path/'new';output.mkdir()
    bank=checkpoint.restore(output)
    assert bank[0]['card']==source
    assert (output/bank[0]['memory_file']).read_bytes()==raw
    assert not (output/'cells.json').exists()
    assert bank[0]['origin_card']['path']=='origin/source.json'
    with pytest.raises(FileExistsError): checkpoint.restore(output)
    c.verify_restored_entry(output,checkpoint.initial_bank()[0],checkpoint)
    (output/bank[0]['memory_file']).write_bytes(b'{}')
    with pytest.raises(ValueError): c.verify_restored_entry(output,checkpoint.initial_bank()[0],checkpoint)


def test_restore_rejects_false_content_identity(tmp_path,monkeypatch):
    checkpoint,_,_=checkpoint_with_one_card(tmp_path,monkeypatch)
    checkpoint.document['restored_cards'][0]['sha256']='f'*64
    output=tmp_path/'new';output.mkdir()
    with pytest.raises(ValueError): checkpoint.restore(output)


def test_suffix_assignments_are_original_objects_and_restored_config_is_truthful(tmp_path,monkeypatch):
    checkpoint,_,_=checkpoint_with_one_card(tmp_path,monkeypatch)
    rows=runner.assignments(inventory.repo_spec('sympy'))
    checkpoint.document.update(assignments=rows[12:],origin_source_pins_sha256='a'*64,origin_config_sha256='b'*64)
    base={'assignments':rows,'initial_bank':[],'historical_cards_allowed':False,'solver_seconds':900,'task_order':['unchanged']}
    applied=c.apply_configuration(base,checkpoint)
    assert applied['assignments']==rows[12:] and len(applied['assignments'])==8
    assert [x['position'] for x in applied['assignments']]==[7,7,8,8,9,9,10,10]
    assert applied['initial_bank']==checkpoint.initial_bank()
    assert applied['historical_cards_allowed']=='only_explicit_pinned_restored_checkpoint'
    assert base['initial_bank']==[] and applied['task_order']==base['task_order'] and applied['solver_seconds']==900


def test_bank_evolution_retains_initial_cards_but_none_observes_empty(tmp_path,monkeypatch):
    checkpoint,_,_=checkpoint_with_one_card(tmp_path,monkeypatch)
    rows=[{'cell_id':'new-none','arm':'none'},{'cell_id':'new-memory','arm':'memory'}]
    entries=checkpoint.initial_bank();cells=[]
    for row in rows:
        state=entries if row['arm']=='memory' else []
        path=tmp_path/'stage/selections'/f"{row['cell_id']}.json";path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps({'bank_before':state}))
        cells.append({'stage':'stage','memory_admitted':False,'bank_before_sha256':c.canonical(state),
            'bank_after_sha256':c.canonical(state),'bank_size_before':len(state),'bank_size_after':len(state)})
    c.verify_bank_evolution(tmp_path,rows,cells,{'entries':entries},checkpoint)
    cells[0]['bank_size_before']=1
    with pytest.raises(ValueError): c.verify_bank_evolution(tmp_path,rows,cells,{'entries':entries},checkpoint)
    cells[0]['bank_size_before']=0
    path=tmp_path/'stage/selections/new-memory.json';path.write_text(json.dumps({'bank_before':[]}))
    with pytest.raises(ValueError): c.verify_bank_evolution(tmp_path,rows,cells,{'entries':entries},checkpoint)

@pytest.mark.parametrize('damage',[None,'card_hash','origin_bytes','future','none_leak'])
def test_actual_input_auditor_accepts_only_pinned_earlier_restored_sources_without_old_cells(tmp_path,monkeypatch,damage):
    from test_rsi_multirepo_codex_audit import fixture
    from tools.rsi_memory_study import multirepo_codex_audit as audit
    output,row,cell,telemetry,selection,spec=fixture(tmp_path,monkeypatch,memory=True)
    # The old source row is absent from the new run, rather than copied into it.
    (output/'cells.json').write_text(json.dumps([cell]))
    entry=selection['bank_before'][0]
    entry['origin_card']=c._pin(output/entry['memory_file'],output)
    checkpoint=SimpleNamespace(initial_bank=lambda:[deepcopy(entry)])
    monkeypatch.setattr(c,'checkpoint_for_config',lambda *args:checkpoint)
    realverify=c._verify
    monkeypatch.setattr(c,'_verify',lambda pin:realverify(pin,output))
    if damage=='card_hash':entry['sha256']='f'*64
    if damage=='origin_bytes':entry['origin_card']['sha256']='f'*64
    if damage=='future':entry['source_position']=row['position']
    if damage=='none_leak':row['arm']='none'
    checks={}
    check=lambda name,value:checks.update({name:bool(value)})
    if damage in ('card_hash','origin_bytes'):
        with pytest.raises(ValueError):audit._memory_input(output,row,cell,selection,spec,check)
    else:
        _,_,_,cards,body=audit._memory_input(output,row,cell,selection,spec,check)
        assert bool(cards) and bool(body)
        assert all(checks.values()) is (damage is None)
    assert len(json.loads((output/'cells.json').read_text()))==1


def test_unpinned_suffix_is_rejected_by_default_frozen_cover(tmp_path,monkeypatch):
    from test_rsi_multirepo_codex_audit import fixture
    from tools.rsi_memory_study import multirepo_codex_audit as audit
    output,row,cell,telemetry,selection,spec=fixture(tmp_path,monkeypatch)
    p=output/'sequence-seal.json';seal=json.loads(p.read_text())
    seal['config']['assignments']=[row];seal['config_sha256']=c.canonical(seal['config']);p.write_text(json.dumps(seal))
    _,checks=audit._frozen_checks(output,spec)
    assert checks['frozen_config_and_full_task_cover'] is False


def test_default_assignment_cover_still_rejects_suffix_and_nonempty_none():
    from tools.rsi_memory_study.run_multirepo import check_bank
    from tools.rsi_memory_study.multirepo_audit import _registered_cover
    spec=inventory.repo_spec('sympy');rows=runner.assignments(spec)
    assert _registered_cover(rows,spec) and not _registered_cover(rows[12:],spec)
    with pytest.raises(ValueError):check_bank([{'card':None}],rows[12])


def test_both_provider_qualification_default_banks_are_empty(monkeypatch):
    monkeypatch.setattr(runner,'require_binding',lambda b,s:b)
    spec=inventory.qualification_spec()
    for config in (runner.configuration(spec,binding(spec),trial_identity='new-codex'),
                   claude.configuration(spec,trial_identity='new-claude')):
        assert config['initial_bank']==[] and len(config['assignments'])==3
        assert 'restored_checkpoint' not in config
        assert config['solver_seconds']==900 and config['formal_attempts']==1


def test_suffix_requires_explicit_fresh_trial_before_reading_checkpoint(monkeypatch):
    monkeypatch.setattr(c,'_pin',lambda *args:pytest.fail('checkpoint IO before trial guard'))
    spec=SimpleNamespace(repo_id='pytest',qualification=False)
    with pytest.raises(ValueError,match='new qualification trial'):
        c.load_checkpoint('unused','a'*64,spec=spec,base_configuration={'schema':runner.SCHEMA})


@pytest.mark.parametrize('changed',['solver_seconds','image','assignments','initial_bank','writeback_rule'])
def test_restored_configuration_cannot_change_original_mechanism(monkeypatch,changed):
    spec=SimpleNamespace(repo_id='pytest',qualification=False,metadata=lambda:{'repo_id':'pytest'})
    prior={'schema':runner.SCHEMA,'repo_spec':spec.metadata(),'solver_seconds':900,'image':'pinned',
        'assignments':['original'],'initial_bank':[],'writeback_rule':'dual_PASS'}
    current={**prior,'trial_identity':'new-trial'}
    current[changed]='changed'
    monkeypatch.setattr(c,'_pin',lambda path:{'path':'checkpoint.json','sha256':'a'*64})
    monkeypatch.setattr(c,'_verify',lambda pin:b'{}')
    monkeypatch.setattr(c,'_validate_manifest',lambda value:{'config':prior})
    monkeypatch.setattr(c,'replay_origin',lambda *a,**k:pytest.fail('changed mechanism reached archived replay'))
    with pytest.raises(ValueError,match='execution mechanism'):
        c.load_checkpoint('checkpoint.json','a'*64,spec=spec,base_configuration=current)
