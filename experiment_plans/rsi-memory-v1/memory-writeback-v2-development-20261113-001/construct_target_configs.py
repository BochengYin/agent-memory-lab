"""Materialize finite v2 experiment configs only from actual admitted source captures.

No actors, Docker, external network, hidden evaluator or reference material are
opened. Source snapshot trees are integrity-hashed by the existing verifier.
Run with qualification, target, or retention after those source cells close.
"""
from pathlib import Path
import argparse
import hashlib
import json

ROOT = Path(__file__).resolve().parents[3]
PLAN = Path(__file__).resolve().parent
PREPARATION = ROOT / 'artifacts/rsi-memory-v1/memory-writeback-v2-development-20261113-001/preparation-001.json'
PREPARATION_SHA256 = 'aedb8930db82629c5b2a3452f016539719eb8eb23c41089d723144c593b5c493'

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def read(path):
    return json.loads(path.read_bytes())

def write_new(path, value):
    with path.open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n')

def source_spec(preparation, tag):
    spec = preparation['source_configs'][tag]
    request_path = ROOT / spec['path']
    if sha(request_path.read_bytes()) != spec['sha256']:
        raise ValueError('source configuration changed')
    campaign = ROOT / spec['output']
    terminal = read(campaign / 'terminal.json')
    rows = read(campaign / 'cells.json')
    if (terminal.get('status') != 'finished' or terminal.get('recorded_cells') != 1
            or len(rows) != 1 or rows[0].get('cell_id') != spec['cell_id']
            or rows[0].get('stage') != spec['stage'] or rows[0].get('status') != 'completed'
            or not all(rows[0].get(key) is True for key in
                       ('source', 'target_pass', 'regression_pass', 'cleanup_proven'))):
        raise ValueError('source must be one actually closed successful cell')
    row = rows[0]
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card
    card = read_transferable_memory_card(campaign, row['memory_file'])
    return {'root': spec['output'], 'relative_path': row['memory_file'],
            'sha256': card.content_sha256}, card

def admit(preparation, source, scenario, task):
    from tools.rsi_memory_study.source_evidence import admit_transferable_source_memory
    declared = preparation['descriptor']
    card, proof = admit_transferable_source_memory(ROOT / source['root'], source['relative_path'],
        source['sha256'], target_scenario_id=scenario, target_task_id=task, arm='matched',
        declared_edges_path=ROOT / declared['path'], expected_descriptor_sha256=declared['sha256'])
    return card, proof

def memory(cards):
    return {'variant_id': 'transferable-lesson-v2', 'cards': cards,
            'max_bytes': 6000, 'max_tokens': 2048}

def row(task, repetition, arm, card_memory=None, suffix=''):
    value = {'cell_id': task + '-r' + str(repetition) + '-' + (suffix or arm),
             'scenario_id': 'swe-context-sympy-10', 'task_id': task,
             'family': 'memory-writeback-v2-development', 'role': 'target',
             'arm': arm, 'repetition': repetition}
    if card_memory is not None:
        value['memory'] = card_memory
    return value

def materialize(preparation, tag, rows, proofs, extra):
    from tools.rsi_memory_study.run_stage import validate_config
    config = {**preparation['common_config'], 'stage': 'stage2-' + tag,
              'output': 'artifacts/rsi-memory-v1/memory-writeback-v2-development-20261113-001/' + tag + '-001',
              'purpose': 'DEVELOPMENT ONLY; sympy hidden target was disclosed during design. Fresh sessions, solver MED/900, one final evaluation each. No held-out conclusions.',
              'cells': rows}
    validate_config(config)
    path = PLAN / (tag + '.json')
    proof_path = PLAN / (tag + '-formation-proof.json')
    write_new(proof_path, {'schema': 'rsi-memory-v1.v2-config-formation-proof/v1',
        'preparation_sha256': PREPARATION_SHA256, 'descriptor': preparation['descriptor'],
        'source_admissions': proofs, 'development_contamination': preparation['contamination'],
        'heldout_private_read': False, 'actor_provider_Docker_run': False,
        'condition': extra})
    write_new(path, config)
    return {'path': str(path.relative_to(ROOT)), 'sha256': sha(path.read_bytes()),
            'formation_proof_path': str(proof_path.relative_to(ROOT)),
            'formation_proof_sha256': sha(proof_path.read_bytes()), 'cells': len(rows)}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('qualification', 'target', 'retention'))
    args = parser.parse_args()
    raw = PREPARATION.read_bytes()
    if sha(raw) != PREPARATION_SHA256:
        raise ValueError('preparation commitment changed')
    preparation = json.loads(raw)
    declared = preparation['descriptor']
    if sha((ROOT / declared['path']).read_bytes()) != declared['sha256']:
        raise ValueError('source pool commitment changed')
    outputs = []
    if args.mode == 'qualification':
        from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import concept_overlap
        source, card = source_spec(preparation, 'v2-qualification-numeric-source')
        scenario = 'memory-probe-synthetic-v2'
        _, proof = admit(preparation, source, scenario, 'numeric-related-v1')
        tasks = ROOT / 'benchmarks/coding_agent_memory_continuity/repository_scenarios' / scenario / 'public/coding_tasks'
        query = (tasks / 'numeric-related-v1.md').read_text()
        positive_hits = list(concept_overlap(card, query))
        if not positive_hits:
            raise ValueError('public related source has no concept hit; positive memory qualification would be untested')
        def qrow(task, suffix, mem):
            value = row(task, 1, 'none' if mem is None else 'matched', mem, suffix)
            value.update(scenario_id=scenario, role='calibration', family='public-v2-qualification')
            return value
        rows = [qrow('numeric-related-v1', 'none', None),
                qrow('numeric-related-v1', 'v2', memory([source]))]
        proofs = [proof]
        zero = None
        candidates = ('render-related-python-v1', 'render-options-python-v1', 'render-unrelated',
                      'numeric-unrelated', 'numeric-columns-v1', 'render-related-sql-v2')
        for task in candidates:
            if not concept_overlap(card, (tasks / (task + '.md')).read_text()):
                _, zero_proof = admit(preparation, source, scenario, task)
                zero = task; proofs.append(zero_proof)
                rows.append(qrow(task, 'v2-zero-concepts', memory([source])))
                break
        outputs.append(materialize(preparation, 'v2-qualification-targets', rows, proofs,
            {'scope': 'public synthetic excluded from original development quality counts',
             'positive_concept_hits': positive_hits, 'zero_concept_task': zero,
             'zero_control_unavailable': zero is None, 'hidden_or_reference_read': False}))
    elif args.mode == 'target':
        from tools.rsi_memory_study.legacy_source import (
            PILOT_ROOT, PILOT_MEMORY, PILOT_MEMORY_SHA256, admit_legacy_pilot_memory,
        )
        source, card = source_spec(preparation, 'v2-development-source-exp-19487')
        _, proof = admit(preparation, source, 'swe-context-sympy-10', 'rel-19484')
        legacy = {'root': PILOT_ROOT, 'relative_path': PILOT_MEMORY,
                  'sha256': PILOT_MEMORY_SHA256, 'legacy_pilot': True}
        _, legacy_proof = admit_legacy_pilot_memory(ROOT, legacy,
            target_scenario_id='swe-context-sympy-10', target_task_id='rel-19484', arm='matched')
        rows = []
        for repetition in (1, 2, 3):
            rows += [row('rel-19484', repetition, 'none'),
                     row('rel-19484', repetition, 'matched', legacy, 'v1-original-pilot'),
                     row('rel-19484', repetition, 'matched', memory([source]), 'v2-lesson')]
        outputs.append(materialize(preparation, 'v2-development-rel19484-three-arms', rows,
            [proof, legacy_proof], {'chronological_order': ['none', 'v1-original-pilot', 'v2-lesson'] * 3,
             'replicates_per_condition': 3, 'mechanism_frozen_for_this_stage': True,
             'v1_original_unchanged': True,
             'limitation': 'Historical v1 source used a different CLI/source budget; this compares whole memory conditions, not an isolated writeback-text treatment.'}))
    else:
        source_specs = [source_spec(preparation, 'v2-development-source-' + task)[0]
                        for task in ('exp-18199', 'exp-19487', 'exp-21055')]
        tasks = ('rel-17377', 'rel-18212', 'rel-19558', 'rel-21203', 'rel-21309', 'rel-9384')
        for number in range(3):
            rows = []; proofs = []
            for task in tasks[number * 2:number * 2 + 2]:
                for source in source_specs:
                    _, proof = admit(preparation, source, 'swe-context-sympy-10', task)
                    proofs.append(proof)
                for repetition in (1, 2, 3):
                    rows += [row(task, repetition, 'none'),
                             row(task, repetition, 'matched', memory(source_specs), 'v2-bank')]
            outputs.append(materialize(preparation, 'v2-development-retention-' + str(number + 1),
                rows, proofs, {'replicates_per_condition_per_task': 3,
                    'bank_order': ['exp-18199', 'exp-19487', 'exp-21055'],
                    'bank_order_rule': 'predeclared official source positions; source formation sessions are independent, not a code continuation',
                    'source_candidates_reused_as_target_workspace': False,
                    'none_pairing': 'same task/repetition, fresh session and same900 solver budget',
                    'replay_control_tasks': [task for task in tasks[number * 2:number * 2 + 2]
                                           if task in ('rel-18212', 'rel-19558')],
                    'replay_limit': 'Official earlier task audit labels rel18212 and rel19558 as replay controls; do not count them as distinct transfer families.'}))
    print(json.dumps({'status': 'CONFIGS_MATERIALIZED_NOT_RUN', 'mode': args.mode,
                      'configs': outputs, 'provider_Docker_started': False}, indent=2))

if __name__ == '__main__':
    main()
