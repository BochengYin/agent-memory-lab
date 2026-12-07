"""Exploratory source-code-example accumulation, with prospectively reserved controls."""
from dataclasses import asdict
import argparse
import json
from pathlib import Path

from agent_memory_lab.experiment_orchestrator import pandas_accumulation_run as base
from agent_memory_lab.experiment_orchestrator import pandas_accumulation_followup as follow
from agent_memory_lab.experiment_orchestrator.pandas_memory_examples import extract_examples, example_banks
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import BankSnapshot, PublicMemoryQuery, validate_card
from agent_memory_lab.experiment_orchestrator.pandas_memory_delivery import freeze_selection
from agent_memory_lab.experiment_orchestrator.pandas_accumulation_eval import write_new

ROOT = base.ROOT
OUT = ROOT / 'artifacts/pandas-accumulation-v4'
CONTROL = ROOT / 'artifacts/pandas-accumulation-v3'


def initialize():
    assert not (OUT / 'plan.json').exists(), 'do not overwrite a frozen study'
    # These controls are reserved before inspecting their target outcomes.
    assert all(not (CONTROL / 'runs' / f'r{i}-none/result.json').exists() for i in (1, 2)), 'control results already observed'
    _, seed_source = base.source_evidence(base.SEED, 'large-test-all-methods')
    _, info_source = follow.admitted_info_evidence(follow.SOURCE, 'large-test-info')
    seed_root = base.SEED / 'work/private-candidate-snapshots/position-1'
    seed, skipped_seed = extract_examples(seed_root / 'task-entry', seed_root / 'attempt-1', seed_source,
                        repo='pandas', revision=base.UPSTREAM, token_count=base.tokens)
    update, skipped_update = extract_examples(follow.SOURCE / 'work/private-candidate-snapshots/position-1/task-entry',
                         follow.POSTHOC / 'candidate', info_source, repo='pandas', revision=base.UPSTREAM, token_count=base.tokens)
    assert seed and update
    banks, maintenance = example_banks(seed, update)
    query = PublicMemoryQuery(**base.read(CONTROL / 'query.json'))
    aliases, bodies = {}, {}
    for arm, bank in banks.items():
        for entry in bank.entries:
            validate_card(entry.card, base.tokens)
        write_new(OUT / 'banks' / (arm + '.json'), bank.to_dict())
        _, audit = freeze_selection(bank, query, base.tokens)
        write_new(OUT / 'retrieval' / (arm + '.json'), audit)
        aliases[arm] = bodies.setdefault(audit['body_sha256'], arm)
    write_new(OUT / 'extraction.json', {'seed_source': asdict(seed_source), 'update_source': asdict(info_source),
                'seed_cards': len(seed), 'update_cards': len(update), 'skipped_seed': skipped_seed,
                'skipped_update': skipped_update, 'maintenance': maintenance,
                'future_query_received_by_extractor': False, 'writer_model_calls': 0})
    write_new(OUT / 'query.json', asdict(query))
    write_new(OUT / 'context-aliases.json', aliases)
    write_new(OUT / 'plan.json', {
        'schema': 'pandas-code-example-accumulation-v4', 'target': follow.TARGET,
        'solver': 'gpt-6-astra', 'effort': 'high', 'max_requests': 300, 'total_seconds': 1800, 'reserve_seconds': 480,
        'primary_metric': 'verified code success within total budget, including retained cutoff patch',
        'sources': ['large-test-all-methods', 'large-test-info'],
        'extraction': 'Every changed whole function fitting a 250-token rendered card; source-only deterministic AST extraction; no truncation.',
        'storage_budget': 'All eligible short examples; different extraction/storage treatment from sparse v3 experience cards.',
        'read_budget': 'Unchanged R0, at most3cards/1200tokens at task start.',
        'maintenance': 'Exact same-scope code deduplicated; different same-scope implementations quarantined, never guessed equivalent.',
        'orders': [list(base.ARMS), list(reversed(base.ARMS))],
        'controls': [str((CONTROL / 'runs' / f'r{i}-none').relative_to(ROOT)) for i in (1, 2)],
        'control_plan_sha256': base.sha(CONTROL / 'plan.json'),
        'control_implementation_seal_sha256': base.sha(CONTROL / 'seal.json'),
        'control_results_absent_at_freeze': True,
        'limitations': [
            'Exploratory follow-up after sparse writer/R0 non-exposure; no claim of confirmatory inference.',
            'One distinct target, two executions per unique context; aliases are not independent observations.',
            'Concrete source implementation reuse; substantial shared deleted-function overlap, not abstract transfer.',
            'Controls run before memory cells, so elapsed-time comparisons can have temporal confounding.',
            'All groups use same model, prompt deadline, task, baseline, test scope and primary metric.',
            'Regression conclusions limited to five initially passing describe groups, not the full pandas suite.',
        ]})
    files = [Path(__file__).resolve(), Path(follow.__file__).resolve(), Path(base.__file__).resolve(),
             Path(__file__).with_name('pandas_memory_examples.py'), Path(__file__).with_name('pandas_accumulation_eval.py'),
             Path(__file__).with_name('pandas_memory_bank.py'), Path(__file__).with_name('pandas_goal_control.py')]
    write_new(OUT / 'seal.json', {str(p.relative_to(ROOT)): base.sha(p) for p in files})


def run():
    for relative, digest in base.read(OUT / 'seal.json').items():
        assert base.sha(ROOT / relative) == digest
    plan = base.read(OUT / 'plan.json')
    assert base.sha(CONTROL / 'plan.json') == plan['control_plan_sha256']
    assert base.sha(CONTROL / 'seal.json') == plan['control_implementation_seal_sha256']
    assert (CONTROL / 'finished.json').exists(), 'wait for sequential controls to finish before model work'
    controls = []
    for relative in plan['controls']:
        directory = ROOT / relative
        result = base.read(directory / 'result.json')
        score = base.read(directory / 'code-at-stop.json')
        assert result['cleanup_proven'] and score['total_budget_respected']
        controls.append({'directory': relative, 'result_sha256': base.sha(directory / 'result.json'),
                         'score_sha256': base.sha(directory / 'code-at-stop.json')})
    write_new(OUT / 'control-references.json', controls)
    base.OUT, follow.OUT = OUT, OUT
    base.PandasGoalControl = follow.BudgetAwareGoalControl
    campaign = base.Campaign()
    query = PublicMemoryQuery(**base.read(OUT / 'query.json'))
    selections = {}
    for arm in base.ARMS:
        bank = BankSnapshot.from_dict(base.read(OUT / 'banks' / (arm + '.json')))
        selected, audit = freeze_selection(bank, query, base.tokens)
        # Dataclass tuples round-trip as JSON arrays in the persisted audit.
        assert base.read(OUT / 'retrieval' / (arm + '.json')) == json.loads(json.dumps(audit))
        selections[arm] = selected
    aliases = base.read(OUT / 'context-aliases.json')
    for repetition, order in enumerate(plan['orders'], 1):
        seen = {'none'}
        for arm in order:
            canonical = aliases[arm]
            if canonical in seen:
                continue
            seen.add(canonical)
            identity = f'r{repetition}-{canonical}'
            result = campaign.solve(identity, follow.TARGET, selection=selections[canonical])
            follow.score_at_stop(identity, result)
    write_new(OUT / 'finished.json', {'status': 'completed', 'aliases': aliases,
                'distinct_target_tasks': 1, 'source_tasks': 2, 'shared_control_executions': 2,
                'new_memory_executions': 2 * (len(set(aliases.values())) - 1)})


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
