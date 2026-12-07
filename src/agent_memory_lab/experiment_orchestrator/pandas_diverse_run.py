"""Prospectively frozen source-diverse readout of the same v4 example banks."""
import argparse
import json
from pathlib import Path

from agent_memory_lab.experiment_orchestrator import pandas_accumulation_run as base
from agent_memory_lab.experiment_orchestrator import pandas_accumulation_followup as follow
from agent_memory_lab.experiment_orchestrator import pandas_example_run as examples
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import BankSnapshot, PublicMemoryQuery
from agent_memory_lab.experiment_orchestrator.pandas_diverse_retrieval import freeze_diverse_selection
from agent_memory_lab.experiment_orchestrator.pandas_accumulation_eval import write_new

ROOT = base.ROOT
OUT = ROOT / 'artifacts/pandas-accumulation-v5'
LIBRARY = examples.OUT
CONTROL = examples.CONTROL


def initialize():
    assert not (OUT / 'plan.json').exists()
    assert not any((p / 'result.json').exists() for p in (CONTROL / 'runs').glob('*')), 'freeze before control outcomes'
    query = PublicMemoryQuery(**base.read(LIBRARY / 'query.json'))
    aliases, bodies = {}, {}
    for arm in base.ARMS:
        bank = BankSnapshot.from_dict(base.read(LIBRARY / 'banks' / (arm + '.json')))
        _, audit = freeze_diverse_selection(bank, query, base.tokens)
        write_new(OUT / 'retrieval' / (arm + '.json'), audit)
        aliases[arm] = bodies.setdefault(audit['body_sha256'], arm)
        if arm in ('none', 'fixed'):
            assert audit['body_sha256'] == base.read(LIBRARY / 'retrieval' / (arm + '.json'))['body_sha256']
    write_new(OUT / 'context-aliases.json', aliases)
    write_new(OUT / 'plan.json', {
        'schema': 'pandas-source-diverse-accumulation-v5', 'target': follow.TARGET,
        'bank_source': str(LIBRARY.relative_to(ROOT)), 'library_plan_sha256': base.sha(LIBRARY / 'plan.json'),
        'extraction_unchanged': True, 'retrieval': 'R1: unchanged R0 eligibility/scores, source round-robin, at most3cards/1200tokens',
        'shared_none_controls': [str((CONTROL / 'runs' / f'r{i}-none').relative_to(ROOT)) for i in (1, 2)],
        'shared_fixed_controls': [str((LIBRARY / 'runs' / f'r{i}-fixed').relative_to(ROOT)) for i in (1, 2)],
        'control_results_absent_at_freeze': True, 'fixed_injected_body_identical_to_R0': True,
        'solver_effort': 'high', 'total_seconds': 1800, 'max_requests': 300,
        'primary_metric': 'verified code success within total budget, including retained cutoff patch',
        'orders': [['append', 'maintained'], ['maintained', 'append']],
        'limits': ['Exploratory one-target experiment; concrete implementation reuse, not abstract generalization.',
                   'Shared controls and identical-context aliases are not new independent observations.',
                   'Sequential condition blocks permit temporal confounding, especially in latency.',
                   'Regression scope is the five initially passing describe file groups only.']})
    files = [Path(__file__).resolve(), Path(__file__).with_name('pandas_diverse_retrieval.py'),
             Path(follow.__file__).resolve(), Path(examples.__file__).resolve(), Path(base.__file__).resolve()]
    seal = {str(p.relative_to(ROOT)): base.sha(p) for p in files}
    for p in (LIBRARY / 'banks').glob('*.json'):
        seal[str(p.relative_to(ROOT))] = base.sha(p)
    write_new(OUT / 'seal.json', seal)


def run():
    for relative, digest in base.read(OUT / 'seal.json').items():
        assert base.sha(ROOT / relative) == digest
    assert (LIBRARY / 'finished.json').exists(), 'finish earlier model work first'
    plan = base.read(OUT / 'plan.json')
    assert base.sha(LIBRARY / 'plan.json') == plan['library_plan_sha256']
    for relative in plan['shared_none_controls'] + plan['shared_fixed_controls']:
        result = base.read(ROOT / relative / 'result.json')
        score = base.read(ROOT / relative / 'code-at-stop.json')
        assert result['cleanup_proven'] and score['total_budget_respected']
    query = PublicMemoryQuery(**base.read(LIBRARY / 'query.json'))
    selections = {}
    for arm in base.ARMS:
        bank = BankSnapshot.from_dict(base.read(LIBRARY / 'banks' / (arm + '.json')))
        selected, audit = freeze_diverse_selection(bank, query, base.tokens)
        assert base.read(OUT / 'retrieval' / (arm + '.json')) == json.loads(json.dumps(audit))
        selections[arm] = selected
    base.OUT, follow.OUT = OUT, OUT
    base.PandasGoalControl = follow.BudgetAwareGoalControl
    campaign = base.Campaign()
    aliases = base.read(OUT / 'context-aliases.json')
    for repetition, order in enumerate(plan['orders'], 1):
        seen = {'none', 'fixed'}
        for arm in order:
            canonical = aliases[arm]
            if canonical in seen:
                continue
            seen.add(canonical)
            identity = f'r{repetition}-{canonical}'
            result = campaign.solve(identity, follow.TARGET, selection=selections[canonical])
            follow.score_at_stop(identity, result)
    write_new(OUT / 'finished.json', {'status': 'completed', 'aliases': aliases, 'distinct_target_tasks': 1})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--init', action='store_true')
    parser.add_argument('--run', action='store_true')
    args = parser.parse_args()
    if args.init:
        initialize()
    if args.run:
        run()


if __name__ == '__main__':
    main()
