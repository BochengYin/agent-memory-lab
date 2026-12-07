"""Parent lifecycle and metric tests with fake Popen and metadata only."""
import json
from pathlib import Path

import pytest

from tools.rsi_memory_study import run_multirepo_suite as s
from tools.rsi_memory_study.multirepo_inventory import repo_spec, qualification_spec


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, ensure_ascii=False) + '\n')


def fixture(monkeypatch, tmp_path):
    monkeypatch.setattr(s, 'ROOT', tmp_path)
    source = tmp_path / 'src' / 'fixture.py'; source.parent.mkdir(); source.write_text('FROZEN = True\n')
    pins = {'src/fixture.py': s._sha(source)}
    monkeypatch.setattr(s, '_current_pins', lambda: dict(pins))
    monkeypatch.setattr(s, 'verify_repo_files', lambda spec: {'repo_spec': spec.metadata(), 'public_tasks': {t: 'public' for t in spec.task_ids}})
    monkeypatch.setattr(s, '_replay', lambda output, _spec: s._read(output / 'sequence-independent-audit.json'))
    campaign = tmp_path / s.CAMPAIGN_PATH; campaign.mkdir(parents=True)
    for repo_id in s.QUEUE:
        environment(campaign, repo_id)
    q = campaign / 'qualification-001'; spec = qualification_spec(); config = s._configuration(spec)
    proof = {'proof_valid': True, 'issues': [], 'repo_spec': spec.metadata(), 'registered_cells': 3, 'recorded_cells': 3}
    write(q / 'sequence-independent-audit.json', proof)
    write(q / 'sequence-seal.json', {'config': config, 'config_sha256': s._canonical(config), 'source_pins': pins, 'source_pins_sha256': s._canonical(pins)})
    write(q / 'sequence-report.json', {'rows': [{}, {}, {}]})
    write(q / 'sequence-closed.json', {'status':'COMPLETED','source_pins_unchanged':True,'expected_cells':3,'completed_cells':3})
    return campaign, q / 'sequence-independent-audit.json', pins


def environment(campaign, repo_id, version='001'):
    spec = repo_spec(repo_id); folder = campaign / ('environment-preflight-' + version) / repo_id
    inventory = {'repo_spec': spec.metadata(), 'public_tasks': {t: 'public' for t in spec.task_ids}}
    write(folder / 'inventory.json', inventory)
    tasks = []
    for task_id in spec.task_ids:
        baseline, smoke = folder / task_id / 'result.json', folder / task_id / 'smoke.json'
        write(baseline, {'status':'completed','owned_cleanup_proven':True})
        write(smoke, {'cleanup_proven':True,'exit_code':0,'result':{'ok':True}})
        tasks.append({'repo':repo_id,'task_id':task_id,'ready':True,
            'initial_target':'fail','initial_regression':'pass', 'baseline_result':s._ref(baseline),'solver_smoke':s._ref(smoke)})
    write(folder / 'results.json', {'repo_spec':spec.metadata(),'tasks':tasks})
    write(folder / 'closure.json', {'status':'READY','repo':repo_id,'planned_tasks':len(spec.task_ids),
        'checked_tasks':len(spec.task_ids),'provider_called':False,'reference_loaded':False,
        'results_sha256':s._sha(folder/'results.json'),'inventory_sha256':s._sha(folder/'inventory.json')})
    return folder / 'closure.json'


def child_metadata(output, spec, pins, qualification, *, invalid=False):
    config = s._configuration(spec)
    rows = []
    for row in config['assignments']:
        # Target success is independent of an actual regression FAIL.
        rows.append({**row,'status':'completed','target_pass':True,'regression_pass':row['arm']=='none',
            'formal_evidence_valid':True,'sequence_audit':{'proof_valid':True}})
    write(output / 'sequence-independent-audit.json', {'proof_valid':not invalid,'issues':['synthetic'] if invalid else [],
        'repo_spec':spec.metadata(),'registered_cells':len(rows),'recorded_cells':len(rows)})
    write(output / 'sequence-seal.json', {'config':config,'config_sha256':s._canonical(config),
        'source_pins':pins,'native_qualification':qualification})
    write(output / 'sequence-report.json', {'closed':True,'repo_spec':spec.metadata(),'rows':rows})
    write(output / 'sequence-closed.json', {'status':'COMPLETED','expected_cells':len(rows),'completed_cells':len(rows)})


class Process:
    def __init__(self, owner, pid, codes):
        self.owner, self.pid, self.codes, self.done = owner, pid, list(codes), False

    def poll(self):
        if self.done: return self.code
        value = self.codes.pop(0) if len(self.codes) > 1 else self.codes[0]
        if value is not None: self.done, self.code = True, value
        return value

    def terminate(self): raise AssertionError('in-flight children must not be terminated')
    def kill(self): raise AssertionError('in-flight children must not be killed')


class Factory:
    def __init__(self, pins, *, failures=None, invalid=None, spawn_error=None):
        self.pins, self.failures, self.invalid = pins, failures or {}, invalid or set()
        self.spawn_error = spawn_error
        self.calls, self.processes, self.maximum_active = [], [], 0

    def __call__(self, command, **kwargs):
        repo_id, output = command[4], Path(command[5])
        assert all(process.done for process in self.processes), "previous OAuth owner must exit before another launch"
        self.calls.append((repo_id, command, kwargs))
        if repo_id == self.spawn_error: raise OSError('synthetic Popen error')
        assert command[:4] == [str(s.ROOT/'.venv/bin/python'), '-B', '-m', 'tools.rsi_memory_study.run_multirepo']
        assert command[6] == '--qualification-proof' and command[8] == '--environment-preflight'
        assert kwargs['cwd'] == s.ROOT and kwargs['start_new_session'] is True
        assert (s.ROOT/s.CAMPAIGN_PATH/'campaign-plan.json').is_file()
        qualification = s._ref(Path(command[7]))
        child_metadata(output, repo_spec(repo_id), self.pins, qualification, invalid=repo_id in self.invalid)
        kwargs['stdout'].write(b'FAKE owned stdout\n'); kwargs['stdout'].flush()
        kwargs['stderr'].write(b'FAKE owned stderr\n'); kwargs['stderr'].flush()
        # A second child must wait until this process has an observed exit.
        proc = Process(self, 3000 + len(self.calls), [None, None, self.failures.get(repo_id, 0)])
        self.processes.append(proc)
        self.maximum_active = max(self.maximum_active, sum(not p.done for p in self.processes))
        assert self.maximum_active <= 1
        return proc


def test_readonly_preview_is_complete_but_reserves_nothing(monkeypatch, tmp_path):
    campaign, q, _ = fixture(monkeypatch, tmp_path)
    before = {p.relative_to(tmp_path) for p in tmp_path.rglob('*')}
    plan = s.build_plan(campaign, q)
    assert plan['queue'] == ['xarray','pandas','sympy','sphinx'] and plan['max_active'] == 1
    assert plan['registered_cells'] == 62 and plan['planned_tasks_per_arm'] == 31
    assert all(repo['configuration']['max_concurrency'] == 4 and repo['configuration']['max_requests_per_phase'] == 300
        for repo in plan['repositories'])
    assert sum(len(r['configuration']['assignments']) for r in plan['repositories']) == 62
    assert {p.relative_to(tmp_path) for p in tmp_path.rglob('*')} == before


@pytest.mark.parametrize('damage', ['not_ready','count','smoke','reference_sha','qualification','source'])
def test_unsafe_metadata_is_refused_before_any_reservation_or_process(monkeypatch, tmp_path, damage):
    campaign, q, _ = fixture(monkeypatch, tmp_path)
    folder = campaign/'environment-preflight-001'/'sphinx'
    if damage in ('not_ready','count'):
        value = s._read(folder/'closure.json')
        if damage == 'not_ready': value['status'] = 'ENVIRONMENT_NOT_READY'
        else: value['checked_tasks'] = True
        write(folder/'closure.json', value)
    elif damage == 'smoke': write(folder/repo_spec('sphinx').task_ids[0]/'smoke.json', {'exit_code':0,'cleanup_proven':True,'result':{'ok':False}})
    elif damage == 'reference_sha': (folder/'results.json').write_text('{}')
    elif damage == 'qualification':
        value = s._read(q); value['registered_cells'] = 2; write(q, value)
    else: monkeypatch.setattr(s, '_current_pins', lambda: {'newsource':'0'*64})
    with pytest.raises(ValueError): s.build_plan(campaign, q)
    assert not (campaign/'campaign-plan.json').exists() and not (campaign/'runs').exists()


def test_serial_children_fixed_queue_and_target_primary_independent_of_regression(monkeypatch, tmp_path):
    campaign, q, pins = fixture(monkeypatch, tmp_path); factory = Factory(pins)
    result = s.run_campaign(campaign, q, popen=factory, sleep=lambda _: None)
    assert [x[0] for x in factory.calls] == list(s.QUEUE)
    assert factory.maximum_active == 1 and all(p.done for p in factory.processes)
    assert result['status'] == 'COMPLETED' and result['all_owned_children_exited'] is True
    assert result['unstarted_repositories'] == [] and result['model_processes_restarted'] == 0
    assert result['micro31_per_arm']['memory']['target_pass'] == 31
    assert result['micro31_per_arm']['memory']['regression_fail'] == 31
    assert result['micro31_per_arm']['memory']['joint_pass'] == 0
    assert result['macro4_per_arm']['memory'] == 1
    assert len(list((campaign/'campaign-events').glob('*-started.json'))) == 4
    assert len(list((campaign/'campaign-events').glob('*-exited.json'))) == 4
    events = [s._read(path) for path in sorted((campaign/'campaign-events').glob('*.json'))]
    assert [event['event'] for event in events] == ['launch-reserved','started','exited'] * 4
    assert [event['repo_id'] for event in events if event['event'] == 'started'] == list(s.QUEUE)
    with pytest.raises(ValueError): s.run_campaign(campaign, q, popen=factory, sleep=lambda _: None)
    assert len(factory.calls) == 4


def test_first_nonzero_stops_all_remaining_serial_repositories(monkeypatch, tmp_path):
    campaign, q, pins = fixture(monkeypatch, tmp_path)
    factory = Factory(pins, failures={'xarray':1})
    result = s.run_campaign(campaign, q, popen=factory, sleep=lambda _: None)
    assert [x[0] for x in factory.calls] == ['xarray']
    assert all(p.done for p in factory.processes)
    assert result['status'] == 'INCOMPLETE' and result['unstarted_repositories'] == ['pandas','sympy','sphinx']
    assert result['states']['xarray']['returncode'] == 1 and 'pandas' not in result['states']
    assert result['all_owned_children_exited'] is True
    assert result['micro31_per_arm']['none']['target_fail'] == 0
    assert result['micro31_per_arm']['none']['target_unknown'] == 29


def test_zero_exit_with_invalid_closed_evidence_is_not_campaign_success(monkeypatch, tmp_path):
    campaign, q, pins = fixture(monkeypatch, tmp_path)
    result = s.run_campaign(campaign, q, popen=Factory(pins, invalid={'xarray'}), sleep=lambda _: None)
    assert result['status'] == 'INCOMPLETE' and result['states']['xarray']['returncode'] == 0
    assert result['states']['xarray']['closed_evidence_valid'] is False
    assert result['unstarted_repositories'] == ['pandas','sympy','sphinx']
    assert len(result['states']) == 1
    assert result['micro31_per_arm']['memory']['target_unknown'] == 31
    assert result['micro31_per_arm']['memory']['target_fail'] == 0


def test_popen_exception_preserves_unknown_start_and_does_not_claim_absence(monkeypatch, tmp_path):
    campaign, q, pins = fixture(monkeypatch, tmp_path); factory = Factory(pins, spawn_error='xarray')
    result = s.run_campaign(campaign, q, popen=factory, sleep=lambda _: None)
    assert len(factory.calls) == 1 and result['status'] == 'INCOMPLETE'
    assert result['states']['xarray']['returncode'] is None
    assert result['all_owned_children_exited'] is False and result['all_returned_owned_children_exited'] is True
    assert result['micro31_per_arm']['none']['target_unknown'] == 31


def test_explicit_new_preflight_preserves_failed_prior_attempt_and_is_forwarded_to_child(monkeypatch, tmp_path):
    campaign, q, pins = fixture(monkeypatch, tmp_path)
    old = campaign/'environment-preflight-001'/'pandas'/'closure.json'
    write(old, {'status':'ENVIRONMENT_NOT_READY','repo':'pandas','checked_tasks':1,'provider_called':False})
    new = environment(campaign, 'pandas', version='002')
    factory = Factory(pins)
    result = s.run_campaign(campaign, q, environment_preflights={'pandas':new}, popen=factory, sleep=lambda _: None)
    assert result['status'] == 'COMPLETED'
    plan = s._read(campaign/'campaign-plan.json'); panda = next(r for r in plan['repositories'] if r['repo_id']=='pandas')
    assert panda['environment']['closure'] == s._ref(new)
    assert panda['prior_environment_attempts'][0]['closure'] == s._ref(old)
    assert panda['prior_environment_attempts'][0]['qualified_for_this_launch'] is False
    command = next(call[1] for call in factory.calls if call[0]=='pandas')
    assert command[-1] == str(new)
    assert s._read(old)['status'] == 'ENVIRONMENT_NOT_READY'


def test_preflight_override_cannot_borrow_another_repository(monkeypatch, tmp_path):
    campaign, q, _ = fixture(monkeypatch, tmp_path)
    with pytest.raises(ValueError): s.build_plan(campaign, q,
        environment_preflights={'pandas': campaign/'environment-preflight-001'/'sympy'/'closure.json'})


def test_new_explicit_qualification_version_does_not_overwrite_or_pool_the_old_one(monkeypatch, tmp_path):
    import shutil
    campaign, old, _ = fixture(monkeypatch, tmp_path)
    new = campaign/'qualification-002'
    shutil.copytree(old.parent, new)
    old_bytes = old.read_bytes()
    old_value = s._read(old); old_value['proof_valid'] = False; write(old, old_value)
    failed_bytes = old.read_bytes()
    plan = s.build_plan(campaign, new/'sequence-independent-audit.json')
    assert plan['qualification']['audit'] == s._ref(new/'sequence-independent-audit.json')
    assert old.read_bytes() == failed_bytes and old_bytes != failed_bytes
    assert plan['historical_samples_pooled'] is False
