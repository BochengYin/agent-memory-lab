"""Claude Code replication of the frozen v5 memory contrasts.

The Codex study (v3-v5) never obtained an accumulated-memory execution. This
replication keeps the exact sealed memory inputs, target task, baseline,
budgets, prompt and code-at-stop scoring, and changes only the solver: Claude
Code 2.1.185 in the same offline solver image, model claude-sonnet-5 with
adaptive thinking and CLI effort max, both declared and verified on the wire.
Two independent executions per input condition, in mirrored order. Memory is
never written; the six cells are the whole study.
"""
from dataclasses import asdict
import argparse
import json
import shutil
import time

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator import pandas_accumulation_followup as follow
from agent_memory_lab.experiment_orchestrator import pandas_accumulation_run as base
from agent_memory_lab.experiment_orchestrator import pandas_example_run as examples
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import project_probe_catalog
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import ProductionProbeBackend
from agent_memory_lab.experiment_orchestrator.pandas_accumulation_eval import evaluate, write_new
from agent_memory_lab.experiment_orchestrator.pandas_diverse_retrieval import freeze_diverse_selection
from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import pandas_goal_runtime_profile
from agent_memory_lab.experiment_orchestrator.pandas_goal_resources import resource_runtime_profile
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import BankSnapshot, PublicMemoryQuery
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import claude_explicit_effort_runtime_profile

ROOT = base.ROOT
OUT = ROOT / 'artifacts/pandas-accumulation-v6'
LIBRARY = examples.OUT
PRIOR = ROOT / 'artifacts/pandas-accumulation-v5'
TARGET = follow.TARGET
AGENT, MODEL, EFFORT = 'claude-code', 'claude-sonnet-5', 'max'
MAX_REQUESTS, TOTAL_SECONDS, RESERVE_SECONDS = 300, 1800, 480
ORDERS = (('none', 'fixed', 'append'), ('append', 'fixed', 'none'))
CELLS = tuple(f'r{repetition}-{arm}' for repetition, order in enumerate(ORDERS, 1) for arm in order)


def plan(*, source_attempts=1):
    return ProbePlan('pandas-accumulation-v6-claude',
        (ProbeEpisode('sequence', ProbeTask(base.SCENARIO, TARGET), ProbeTask(base.SCENARIO, 'large-test-info')),),
        agent_id=AGENT, arms=('none',), source_effort='high', reader_effort='high', writer_effort='low',
        source_max_attempts=source_attempts, source_timeout_seconds=TOTAL_SECONDS,
        reader_timeout_seconds=TOTAL_SECONDS, capture_timeout_seconds=180, evaluation_timeout_seconds=180,
        total_wall_seconds=TOTAL_SECONDS)


def profile(frozen):
    """Explicit Claude calibration, then the unchanged offline, budget and resource policies."""
    explicit = claude_explicit_effort_runtime_profile(frozen, model=MODEL, effort=EFFORT)
    return resource_runtime_profile(pandas_goal_runtime_profile(
        explicit, max_model_requests=MAX_REQUESTS, max_model_wall_seconds=TOTAL_SECONDS))


class ClaudeCampaign(base.Campaign):
    def backend(self, *, p=None, goal=None, writer=False):
        if writer:
            raise RuntimeError('this replication reads sealed memory only; it never writes memory')
        return ProductionProbeBackend(p or plan(), solver_image=self.image, profile_transform=profile,
            success_capture=False, scenario_loader=base.load_task, catalog_builder=project_probe_catalog,
            goal_control=goal, diagnostic_idle_seconds=1799, allow_claude_probe=True)


def selections():
    query = PublicMemoryQuery(**base.read(LIBRARY / 'query.json'))
    chosen, audits = {}, {}
    for arm in base.ARMS:
        bank = BankSnapshot.from_dict(base.read(LIBRARY / 'banks' / (arm + '.json')))
        selected, audit = freeze_diverse_selection(bank, query, base.tokens)
        chosen[arm], audits[arm] = selected, json.loads(json.dumps(audit))
    return chosen, audits


def initialize():
    assert not (OUT / 'plan.json').exists(), 'do not overwrite a frozen study'
    assert (PRIOR / 'finished.json').exists(), 'the Codex sequence must have stopped first'
    _, audits = selections()
    aliases, bodies = {}, {}
    for arm in base.ARMS:
        prior = base.read(PRIOR / 'retrieval' / (arm + '.json'))
        assert (audits[arm]['body_sha256'], audits[arm]['tokens']) == (prior['body_sha256'], prior['tokens']), \
            'memory inputs must equal the sealed v5 inputs'
        write_new(OUT / 'retrieval' / (arm + '.json'), audits[arm])
        aliases[arm] = bodies.setdefault(audits[arm]['body_sha256'], arm)
    assert aliases == base.read(PRIOR / 'context-aliases.json')
    write_new(OUT / 'context-aliases.json', aliases)
    write_new(OUT / 'plan.json', {
        'schema': 'pandas-claude-replication-v6', 'target': TARGET, 'agent': AGENT, 'model': MODEL,
        'cli_effort': EFFORT, 'thinking': 'adaptive', 'declared_wire_parameters': ['effort', 'max_tokens', 'thinking_type'],
        'plan_effort_field': 'high: the provider-neutral tier has no max; the trusted process policy rewrites the CLI slot '
                             'and the gateway verifies every request carries the declared effort',
        'solver_image': 'unchanged pandas offline solver image; Claude Code 2.1.185',
        'total_seconds': TOTAL_SECONDS, 'reserve_seconds': RESERVE_SECONDS, 'position_request_budget': MAX_REQUESTS,
        'attempt_request_policy': 'frozen Claude attempt policy unchanged: 100 requests per attempt, 20 per minute; '
                                  'the Codex runs used the same per-attempt controls',
        'memory_inputs': {'bank_source': str(LIBRARY.relative_to(ROOT)), 'library_plan_sha256': base.sha(LIBRARY / 'plan.json'),
                          'retrieval': 'R1 as sealed in v5; bodies byte-identical to v5', 'prior_plan_sha256': base.sha(PRIOR / 'plan.json')},
        'shared_with_codex_study': ['target task and initial baseline', 'five initially passing regression groups',
                                    'memory bodies and token counts', 'prompt, deadline text and 1800-second budget',
                                    'predeclared code-at-stop scoring'],
        'orders': [list(order) for order in ORDERS], 'primary_metric': 'verified code success within total budget, including retained cutoff patch',
        'limits': ['Exploratory one-target replication with a different solver; not comparable to Codex completion rates as a model contrast.',
                   'Two executions per input; identical-context aliases are not independent observations.',
                   'Concrete implementation reuse across overlapping tasks, not abstract transfer to arbitrary features.',
                   'Interleaved order reduces but does not remove temporal confounding; stochastic runs limit causal inference.',
                   'Regression scope is the five initially passing describe file groups only.',
                   'Claude Code emits no Codex item events, so the public tool trace records no commands for these runs.']})
    files = [ROOT / 'src/agent_memory_lab/experiment_orchestrator' / name for name in (
        'pandas_claude_run.py', 'pandas_probe_policy.py', 'pandas_accumulation_run.py', 'pandas_accumulation_followup.py',
        'pandas_accumulation_eval.py', 'pandas_example_run.py', 'pandas_diverse_retrieval.py', 'pandas_memory_bank.py',
        'pandas_goal_control.py', 'pandas_goal_gateway.py', 'pandas_goal_resources.py', 'pandas_probe_network.py',
        'memory_probe_runtime.py')]
    seal = {str(p.relative_to(ROOT)): base.sha(p) for p in files}
    for p in sorted((LIBRARY / 'banks').glob('*.json')):
        seal[str(p.relative_to(ROOT))] = base.sha(p)
    write_new(OUT / 'seal.json', seal)


def score_at_stop(identity, result):
    """The v3-v5 code-at-stop rule, with this study's own evaluator labels."""
    directory = OUT / 'runs' / identity
    if (directory / 'code-at-stop.json').exists():
        return base.read(directory / 'code-at-stop.json')
    start = time.monotonic()
    assert result['cleanup_proven']
    audit = follow.assert_absent(result['run_id'])
    if result['target_pass'] is not None:
        target, regression = result['target_pass'], result['regression_pass']
        mode, evaluation = 'formal_candidate', None
    else:
        retained = directory / 'work/coding-tasks/position-1/materialized-task/candidate'
        snapshot = directory / 'cutoff-snapshot'
        assert not snapshot.exists(), 'uncertain cutoff evaluation must not silently rerun'
        digest = candidate_tree_sha256(retained)
        shutil.copytree(retained, snapshot, ignore=shutil.ignore_patterns('.git'))
        assert candidate_tree_sha256(snapshot) == digest
        evaluation = evaluate(base.load_task(base.SCENARIO_ROOT, TARGET), snapshot, 'pandas-v6-cutoff-' + identity)
        assert candidate_tree_sha256(retained) == digest
        target, regression = evaluation['target_passed'], evaluation['regression_passed']
        mode = 'predeclared_cutoff_patch'
    seconds = result['elapsed_seconds'] + time.monotonic() - start
    scored = {'identity': identity, 'mode': mode, 'target_pass': target, 'regression_pass': regression,
              'code_success': target is True and regression is True and seconds <= TOTAL_SECONDS,
              'total_budget_respected': seconds <= TOTAL_SECONDS, 'total_seconds': seconds,
              'formal_agent_completion': result['safe_completion'], 'original_status': result['status'],
              'original_failure_reason': result['failure_reason'], 'owned_resources_after_cleanup': audit,
              'cutoff_evaluation': evaluation, 'probe_results_supplied_to_writer': False}
    write_new(directory / 'code-at-stop.json', scored)
    print(json.dumps(scored), flush=True)
    return scored


def run(cells=None):
    for relative, digest in base.read(OUT / 'seal.json').items():
        assert base.sha(ROOT / relative) == digest, 'implementation changed after freeze'
    chosen, audits = selections()
    for arm in base.ARMS:
        assert base.read(OUT / 'retrieval' / (arm + '.json')) == audits[arm]
    aliases = base.read(OUT / 'context-aliases.json')
    base.OUT, follow.OUT, base.plan, base.PandasGoalControl = OUT, OUT, plan, follow.BudgetAwareGoalControl
    campaign = ClaudeCampaign()
    for identity in cells or CELLS:
        assert identity in CELLS, identity
        arm = identity.split('-', 1)[1]
        assert aliases[arm] == arm
        result = campaign.solve(identity, TARGET, selection=chosen[arm])
        invocation = OUT / 'runs' / identity / 'invocation.json'
        if not invocation.exists():
            write_new(invocation, {'agent': AGENT, 'model': MODEL, 'cli_effort': EFFORT, 'thinking': 'adaptive',
                                   'plan': asdict(plan()), 'position_request_budget': MAX_REQUESTS,
                                   'attempt_request_policy': 'frozen: 100 per attempt, 20 per minute'})
        score_at_stop(identity, result)
    if all((OUT / 'runs' / cell / 'code-at-stop.json').exists() for cell in CELLS) and not (OUT / 'finished.json').exists():
        write_new(OUT / 'finished.json', {'status': 'completed', 'aliases': aliases,
                                         'distinct_target_tasks': 1, 'executions': len(CELLS)})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--init', action='store_true')
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--cells', nargs='*', default=None, help='identities to execute in order; default all six')
    args = parser.parse_args()
    if args.init:
        initialize()
    if args.run:
        run(args.cells or None)


if __name__ == '__main__':
    main()
