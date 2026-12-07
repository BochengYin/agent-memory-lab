"""Exploratory second study: validated all-methods + info experience -> describe.

The original campaign remains unchanged. Its stopped info patch is separately
admitted as source evidence after offline verification, not promoted to an
official completed original run. New probes use a predeclared code-at-stop metric.
"""
from dataclasses import asdict
import argparse
import ast
import difflib
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import time
from types import SimpleNamespace

from agent_memory_lab.experiment_orchestrator import pandas_accumulation_run as base
from agent_memory_lab.experiment_orchestrator.pandas_accumulation_eval import evaluate, load_task, write_new
from agent_memory_lab.experiment_orchestrator.pandas_goal_control import PandasGoalControl
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import SourceEvidence, PublicMemoryQuery, MemoryCard, initialize_bank, accumulate
from agent_memory_lab.experiment_orchestrator.pandas_memory_delivery import freeze_selection
from agent_memory_lab.experiment_orchestrator.pandas_source_evidence import _declared_symbols
from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256

ROOT = base.ROOT
PRIOR = ROOT / 'artifacts/pandas-accumulation-v2'
OUT = ROOT / 'artifacts/pandas-accumulation-v3'
SOURCE = PRIOR / 'runs/c0-none'
POSTHOC = PRIOR / 'posthoc/c0-none'
TARGET = 'large-test-describe'
ORIGINAL_EXPORTER = base.source_evidence


class BudgetAwareGoalControl(PandasGoalControl):
    def prompt(self, number):
        return super().prompt(number) + (
            '\nOperational deadline: 480 seconds of the 1800-second total are reserved '
            'for verification and cleanup. The solver is stopped at approximately 1315 seconds. '
            'Aim to finish your implementation and submit within 1200 seconds of session start. '
            'Prioritize a working implementation and focused tests over exhaustive visible test runs. '
            'At the cutoff the harness may independently evaluate your frozen patch; '
            'do not rely on an additional coding turn.\n'
        )


def assert_absent(run_id):
    audit = {}
    for name, command in [('containers', ['ps', '-aq']), ('networks', ['network', 'ls', '-q'])]:
        result = subprocess.run(['docker', *command, '--filter', 'label=agent-memory-lab.production-run=' + run_id],
                                capture_output=True, text=True, check=True, timeout=30)
        audit[name] = result.stdout.split()
    assert not any(audit.values()), 'owned resources remain'
    return audit


def baseline_contents(root):
    """Materialization changes permissions; require every original path and byte."""
    return {p.relative_to(root).as_posix(): ('directory' if p.is_dir() else base.sha(p))
            for p in root.rglob('*') if p.relative_to(root).parts[0] != '.git'
            and not (p.parent == root and p.name in ('.agents', '.codex') and p.is_dir() and not any(p.iterdir()))}


def changed_symbols(before, after, path):
    """Bound the writer's symbol allowlist to declarations touched by this source."""
    old, new = before.splitlines(), after.splitlines()
    ranges = [[], []]
    for tag, a, b, c, d in difflib.SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
        if tag != 'equal':
            ranges[0].append((a + 1, max(a + 1, b)))
            ranges[1].append((c + 1, max(c + 1, d)))
    found = set()
    module = path.removesuffix('.py').replace('/', '.')
    for text, spans in zip((before, after), ranges):
        def visit(body, parents=()):
            for node in body:
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    name = '.'.join((*parents, node.name))
                    if any(lo <= node.end_lineno and hi >= node.lineno for lo, hi in spans):
                        found.update((node.name, name, module + '.' + name))
                    if isinstance(node, ast.ClassDef):
                        visit(node.body, (*parents, node.name))
        visit(ast.parse(text).body)
    return found


def admitted_info_evidence(directory, task):
    if directory != SOURCE:
        return ORIGINAL_EXPORTER(directory, task)
    assert task == 'large-test-info'
    parent = base.read(SOURCE / 'result.json')
    verified = base.read(POSTHOC / 'result.json')
    manifest = base.read(POSTHOC / 'manifest.json')
    telemetry = base.read(SOURCE / 'work/telemetry.json')
    assert parent['cleanup_proven'] and parent['source_gate_passed'] is False
    assert verified['target_passed'] and verified['regression_passed']
    assert all(verified[k] for k in ['guard_assets_verified', 'snapshot_unchanged', 'evaluator_quiescent',
                                    'evaluator_containers_removed', 'retained_source_unchanged', 'network_none'])
    assert manifest['parent_result_sha256'] == base.sha(SOURCE / 'result.json')
    assert telemetry['source'] is False and not telemetry['attempts']
    assert_absent(parent['run_id'])
    candidate = POSTHOC / 'candidate'
    entry = SOURCE / 'work/private-candidate-snapshots/position-1/task-entry'
    final_hash = candidate_tree_sha256(candidate)
    initial_hash = candidate_tree_sha256(entry)
    assert final_hash == verified['snapshot_sha256'] == manifest['retained_snapshot_sha256']
    original = PRIOR / 'preflight/large-test-info/candidate'
    assert candidate_tree_sha256(original) == base.read(PRIOR / 'preflight/large-test-info/result.json')['snapshot_sha256']
    assert baseline_contents(entry) == baseline_contents(original), 'task-entry bytes differ from original baseline'
    changes, paths, symbols = [], [], set()
    for after in sorted((candidate / 'pandas/core').rglob('*.py')):
        relative = after.relative_to(candidate).as_posix()
        before = entry / relative
        if not before.is_file() or before.read_bytes() == after.read_bytes():
            continue
        paths.append(relative)
        symbols.update(changed_symbols(before.read_text(), after.read_text(), relative))
        changes.append({'path': relative, 'before_sha256': base.sha(before), 'after_sha256': base.sha(after),
                        'diff': ''.join(difflib.unified_diff(before.read_text().splitlines(True), after.read_text().splitlines(True),
                                                          fromfile='baseline/' + relative, tofile='verified/' + relative, n=3))})
    public, trace_hashes = [], {}
    for path in sorted((SOURCE / 'public-tool-trace').glob('*.public-tools.json')):
        trace_hashes[path.name] = base.sha(path)
        for item in base.read(path)['records']:
            if item['event'] != 'item.completed' or item['kind'] != 'command_execution':
                continue
            cmd, output = item.get('command', ''), item.get('aggregated_output', '')
            cmd = cmd.get('text', '') if isinstance(cmd, dict) else cmd
            output = output.get('text', '') if isinstance(output, dict) else output
            if 'pytest' in cmd or item.get('exit_code') not in (None, 0):
                public.append({'command': cmd[:2000], 'exit_code': item.get('exit_code'), 'output_tail': output[-3000:],
                               'truncated': len(cmd) > 2000 or len(output) > 3000,
                               'source_trace': path.name, 'source_line': item['source_line']})
    source = SourceEvidence(task, initial_hash, final_hash, telemetry['session_id'],
                            (str((POSTHOC / 'result.json').relative_to(ROOT)), 'sha256:' + base.sha(POSTHOC / 'result.json')), True, True)
    issue = (base.SCENARIO_ROOT / 'public/coding_tasks/large-test-info.md').read_text()
    assert issue == (SOURCE / 'work/coding-tasks/position-1/materialized-task/coding_task/specification.md').read_text()
    evidence = {'schema': 'pandas-offline-admitted-source-evidence/v1', 'source': asdict(source), 'source_task_id': task,
                'public_issue': issue, 'source_plan_sha256': base.sha(SOURCE / 'plan.json'),
                'source_result_sha256': base.sha(SOURCE / 'result.json'), 'telemetry_sha256': base.sha(SOURCE / 'work/telemetry.json'),
                'production_diff_allowlist': paths, 'supported_symbols': sorted(symbols),
                'production_changes_from_task_entry': changes, 'public_tool_observations': public[-18:], 'trace_hashes': trace_hashes,
                'admission': 'Separately verified retained source patch; original timeout classification unchanged.',
                'limits': ['Source-only; no future task or feedback.', 'Do not reproduce the complete patch.',
                           'All original source checks restored; no baseline-passing original info regression groups.',
                           'Successful source verification does not establish future applicability.']}
    assert len(json.dumps(evidence).encode()) < 512 * 1024
    return evidence, source


def initialize():
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / 'plan.json').exists():
        return
    evidence, source = admitted_info_evidence(SOURCE, 'large-test-info')
    query = PublicMemoryQuery.from_description(repo='pandas', upstream_revision=base.UPSTREAM,
                    description=(base.SCENARIO_ROOT / f'public/coding_tasks/{TARGET}.md').read_text())
    write_new(OUT / 'source-admission.json', {'source': asdict(source), 'original_formal_score_changed': False,
                                            'evidence_sha256': hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest(),
                                            'posthoc_result_sha256': base.sha(POSTHOC / 'result.json')})
    write_new(OUT / 'query.json', asdict(query))
    write_new(OUT / 'plan.json', {
        'schema': 'pandas-exploratory-accumulation-v3', 'target': TARGET,
        'source_sequence': ['large-test-all-methods', 'large-test-info'],
        'seed_writer_result_sha256': base.sha(PRIOR / 'writers/seed/result.json'),
        'solver_effort': 'high', 'writer_effort': 'low', 'max_model_requests': 300, 'total_seconds_per_probe': 1800,
        'reserve_seconds': 480, 'primary_metric': 'verified code success within total budget, including retained cutoff patch',
        'formal_agent_completion_separately_reported': True,
        'orders': [list(base.ARMS), list(reversed(base.ARMS))],
        'identical_context_policy': 'collapse byte-identical injected bodies before any target run; aliases share observations, not independent trials',
        'read_policy': 'unchanged R0, public query, task-start, at most 3 cards / 1200 tokens',
        'writer_policy': 'one source-only low writer call, at most 3 cards / 250 tokens each; no target or probe feedback',
        'probe_writes': False, 'limits': [
            'Exploratory task-role selection after v2 results; not a preregistered confirmatory result.',
            'One distinct target and known missing-implementation overlap; no broad generalization.',
            'Source info originally had no passing regression groups; source verification restores original checks only.',
            'Target describe has five initially passing original regression groups; risk claims restricted to those groups.',
            'No unrelated or counterexample tasks; no long-term safety claim.',
        ]})
    files = [Path(__file__).resolve(), Path(base.__file__).resolve(), Path(__file__).with_name('pandas_accumulation_eval.py'),
             Path(__file__).with_name('pandas_goal_control.py'), Path(__file__).with_name('memory_probe_runtime.py')]
    write_new(OUT / 'seal.json', {str(p.relative_to(ROOT)): base.sha(p) for p in files})


def verify_seal():
    for relative, digest in base.read(OUT / 'seal.json').items():
        assert base.sha(ROOT / relative) == digest, 'implementation changed after freeze'
    assert base.sha(PRIOR / 'writers/seed/result.json') == base.read(OUT / 'plan.json')['seed_writer_result_sha256']


def score_at_stop(identity, result):
    directory = OUT / 'runs' / identity
    if (directory / 'code-at-stop.json').exists():
        return base.read(directory / 'code-at-stop.json')
    start = time.monotonic()
    assert result['cleanup_proven']
    audit = assert_absent(result['run_id'])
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
        evaluation = evaluate(load_task(base.SCENARIO_ROOT, TARGET), snapshot, 'pandas-v3-cutoff-' + identity)
        assert candidate_tree_sha256(retained) == digest
        target, regression = evaluation['target_passed'], evaluation['regression_passed']
        mode = 'predeclared_cutoff_patch'
    seconds = result['elapsed_seconds'] + time.monotonic() - start
    scored = {'identity': identity, 'mode': mode, 'target_pass': target, 'regression_pass': regression,
              'code_success': target is True and regression is True and seconds <= 1800,
              'total_budget_respected': seconds <= 1800, 'total_seconds': seconds,
              'formal_agent_completion': result['safe_completion'], 'original_status': result['status'],
              'original_failure_reason': result['failure_reason'], 'owned_resources_after_cleanup': audit,
              'cutoff_evaluation': evaluation, 'probe_results_supplied_to_writer': False}
    write_new(directory / 'code-at-stop.json', scored)
    print(json.dumps(scored), flush=True)
    return scored


def run():
    verify_seal()
    # Explicit composition overrides local to this separately sealed driver process.
    # The v2 source and result files are never edited.
    base.OUT, base.PandasGoalControl, base.source_evidence = OUT, BudgetAwareGoalControl, admitted_info_evidence
    campaign = base.Campaign()
    seed = tuple(MemoryCard.from_dict(c) for c in base.read(PRIOR / 'writers/seed/result.json')['cards'])
    assert seed
    new = campaign.capture('update-info', SOURCE, 'large-test-info')
    assert new, 'no usable source update; do not claim accumulation'
    banks = {a: initialize_bank(a, seed, base.tokens) for a in base.ARMS}
    count = [0]
    study = SimpleNamespace(output=OUT, plan=base.plan(), backend=campaign.backend(writer=True), encode=base.ENCODE)
    def curator(request):
        count[0] += 1
        return base.run_curator(study, request, writer_id='curator-' + str(count[0]))
    for arm in ('append', 'maintained'):
        banks[arm] = accumulate(banks[arm], new, event_id='verified-info-update', token_count=base.tokens,
                                curator=curator if arm == 'maintained' else None)
    selections, aliases, bodies = {}, {}, {}
    query = PublicMemoryQuery(**base.read(OUT / 'query.json'))
    for arm in base.ARMS:
        write_new(OUT / 'banks' / (arm + '.json'), banks[arm].to_dict())
        selection, audit = freeze_selection(banks[arm], query, base.tokens)
        write_new(OUT / 'retrieval' / (arm + '.json'), audit)
        selections[arm] = selection
        digest = audit['body_sha256']
        aliases[arm] = bodies.setdefault(digest, arm)
    write_new(OUT / 'context-aliases.json', aliases)
    for repetition, order in enumerate(base.read(OUT / 'plan.json')['orders'], 1):
        seen = set()
        for arm in order:
            canonical = aliases[arm]
            if canonical in seen:
                continue
            seen.add(canonical)
            identity = f'r{repetition}-{canonical}'
            result = campaign.solve(identity, TARGET, selection=selections[canonical])
            score_at_stop(identity, result)
    write_new(OUT / 'finished.json', {'status': 'completed', 'unique_contexts': len(bodies), 'probe_runs': 2 * len(bodies),
                                     'distinct_target_tasks': 1, 'aliases': aliases})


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
