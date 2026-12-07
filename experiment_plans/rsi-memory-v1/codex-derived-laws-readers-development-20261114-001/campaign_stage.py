"""Finite prospective Codex challenge campaign; no imports of project code."""
from pathlib import Path
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import time

ROOT = Path(__file__).resolve().parents[3]
COHORT = 'codex-derived-laws-readers-development-20261114-001'
CAMPAIGN = 'artifacts/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001'
WORKFLOW_ID = 'codex-lessons-public-challenges-v1'
PHASE_COUNTS = {'candidate': 3, 'old-control': 3, 'none-control': 3, 'confirm': 5}
DEPENDENCIES = {'candidate': (), 'old-control': ('candidate',),
                'none-control': ('candidate', 'old-control'),
                'confirm': ('candidate', 'old-control', 'none-control')}
REQUIRED_CODE = {
    'src/agent_memory_lab/execution/public_checker_challenges.py',
    'src/agent_memory_lab/execution/test_first_host_witness.py',
    'src/agent_memory_lab/experiment_orchestrator/memory_probe_codex_challenge_workflow.py',
    'src/agent_memory_lab/experiment_orchestrator/memory_probe_runtime.py',
    'src/agent_memory_lab/experiment_orchestrator/memory_probe_application.py',
    'src/agent_memory_lab/implementations/execution/production_docker.py',
    'tools/rsi_memory_study/run_stage.py', 'tools/rsi_memory_study/diagnostics.py',
    'tools/rsi_memory_study/profiles.py', 'tools/rsi_memory_study/report.py',
    'tools/rsi_memory_study/public_challenges_report.py',
    'tools/rsi_memory_study/lessons_public_challenges_report.py',
    'tools/rsi_memory_study/workflow_lesson_context.py',
    'src/agent_memory_lab/experiment_orchestrator/memory_probe_codex_lessons_challenge_workflow.py',
    'src/agent_memory_lab/experiment_orchestrator/memory_probe_workflow_lesson_context.py',
    'tools/rsi_memory_study/solver_calibration_report.py',
}
REQUIRED_AUDITOR = {CAMPAIGN + '/audit-preparation-001/' + name for name in (
    'prepare_expected.py', 'expected-metadata.json', 'audit_closed.py',
    'audit_candidate_closed.py', 'audit_old_control_closed.py',
    'audit_none_control_closed.py', 'audit_confirm_closed.py')}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def code_inventory():
    files = {Path(__file__).resolve()}
    for relative in ('src/agent_memory_lab', 'tools/rsi_memory_study',
            'experiment_plans/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001',
            CAMPAIGN + '/audit-preparation-001'):
        files.update((ROOT / relative).rglob('*.py'))
    return {p.relative_to(ROOT).as_posix(): sha(p) for p in sorted(files)}


def inside(relative, *, existing=True):
    require(type(relative) is str and relative and not Path(relative).is_absolute()
        and Path(relative).as_posix() == relative and '..' not in Path(relative).parts,
        'unsafe project-relative path')
    path = ROOT / relative
    require(path.resolve().is_relative_to(ROOT), 'path outside project')
    for part in (path, *path.parents):
        if part == ROOT:
            break
        require(not part.is_symlink(), 'symlink in owned path')
    if existing:
        require(path.is_file() and path.stat().st_size <= 16777216, 'bounded file required')
    return path


def read_ref(ref):
    require(type(ref) is dict and set(ref) == {'path', 'sha256'}
        and type(ref['sha256']) is str and re.fullmatch('[0-9a-f]{64}', ref['sha256']),
        'exact file reference required')
    path = inside(ref['path'])
    require(sha(path) == ref['sha256'], 'referenced bytes changed')
    return json.loads(path.read_bytes())


def write_new(path, value):
    raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
        allow_nan=False) + '\n').encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb', closefd=False) as f:
            f.write(raw); f.flush(); os.fsync(fd)
    finally:
        os.close(fd)
    fd = os.open(Path(path).parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)



def require_source_inputs(protocol, pins):
    """Require real closed source and pre-rendered actual cards before readers."""
    spec = protocol.get('source_inputs')
    require(type(spec) is dict and set(spec) == {'source_protocol', 'source_audit',
        'source_admission', 'source_closure', 'reader_context_precheck'}, 'real closed source inputs required')
    values = {}
    for role, ref in spec.items():
        values[role] = read_ref(ref)
        require(pins.get(ref['path']) == ref['sha256'], 'source input metadata not frozen')
    audit, admission = values['source_audit'], values['source_admission']
    card = protocol.get('new_card')
    require(type(card) is dict and set(card) == {'provenance', 'metadata'}, 'actual new card not bound')
    closure = values['source_closure']
    require(closure.get('schema') == 'rsi-memory-v1.source-writeback-cohort-closure/v1'
        and closure.get('cohort_id') == 'writeback-v4-bounded-derived-laws-source-development-20261114-001'
        and closure.get('status') == 'CLOSED_ADMITTED_SOURCE'
        and all(closure.get(key) is True for key in ('closed', 'all_owned_absent', 'source_pins_unchanged',
            'all_clock_observations_verified', 'real_source_card_admitted'))
        and closure.get('source_independent_audit') == spec['source_audit']
        and closure.get('source_admission') == spec['source_admission']
        and closure.get('real_source_card') == card['metadata']
        and closure.get('real_source_card_root') == card['provenance']['root']
        and closure.get('source_pins', {}).get('sha256') == protocol['source_basis']['source_pins_sha256'],
        'actual complete admitted source4 closure differs')
    require(audit.get('schema') == 'rsi-memory-v1.public-challenge-stage-independent-audit/v1'
        and audit.get('cohort_id') == 'writeback-v4-bounded-derived-laws-source-development-20261114-001'
        and audit.get('phase') == 'source' and audit.get('status') == 'PASS'
        and audit.get('issues') == [] and audit.get('accepted') is True
        and audit.get('audit_source_sha256') == '4fd675d1660ac7592bd1839052d4109bc2fffecb37145b76d9fd37274da5081e'
        and audit.get('expected_metadata_sha256') == '24032fec5773b000fad137ff6b9474d68d6566ac991c3e55eaa9b7b572a19034'
        and audit.get('source_pins_sha256') == protocol['source_basis']['source_pins_sha256']
        and audit.get('source_pins_canonical_sha256') == protocol['source_basis']['source_pins_canonical_sha256']
        and type(audit.get('source_pin_count')) is int and audit['source_pin_count'] == 445
        and audit.get('source_admission_sha256') == spec['source_admission']['sha256'],
        'new source FIRST qualification not closed and admitted')
    require(audit.get('wall_clock_observation', {}).get('status') == 'verified'
        and audit['wall_clock_observation'].get('observer') == protocol['clock_observer']
        and audit['wall_clock_observation'].get('policy') == protocol['wall_clock_policy'],
        'source4 actual clock continuity is unproven')
    rows = audit.get('cells')
    require(type(rows) is list and len(rows) == 1 and all(rows[0].get(k) is True for k in
        ('valid_quality_result', 'target_pass', 'regression_pass', 'cleanup_proven',
         'source_capture_admitted', 'mechanism_eligible')), 'actual source card not safe')
    require(admission.get('schema') == 'rsi-memory-v1.source-capture-admission/v1'
        and admission.get('phase') == 'source' and admission.get('cohort_id') == audit['cohort_id']
        and admission.get('admitted') is True and admission.get('issues') == []
        and admission.get('card') == protocol.get('new_card', {}).get('metadata')
        and admission.get('run_id') == rows[0].get('run_id')
        and admission.get('source_pool') == protocol.get('source_pool')
        and admission.get('proof', {}).get('source_capture_strategy', {}).get('strategy_id')
            == 'transferable-derived-laws-bounded-v4', 'actual v3 source admission differs')
    card = protocol.get('new_card')
    require(type(card) is dict and set(card) == {'provenance', 'metadata'}, 'actual new card not bound')
    provenance, metadata = card['provenance'], card['metadata']
    require(type(provenance) is dict and set(provenance) == {'root', 'relative_path', 'sha256'}
        and metadata['relative_path'] == provenance['relative_path']
        and metadata['content_sha256'] == provenance['sha256']
        and metadata['source_task_id'] == 'exp-19487'
        and pins.get(provenance['root'] + '/' + provenance['relative_path']) == metadata['raw_sha256']
        and sha(inside(provenance['root'] + '/' + provenance['relative_path'])) == metadata['raw_sha256'],
        'actual persisted new card raw/content identity differs')
    contexts = protocol['workflow_contexts']
    for phase in ('candidate', 'confirm'):
        require(contexts[phase] == {'mode': 'lesson', 'variant_id': 'transferable-lesson-v2',
            'cards': [provenance], 'max_bytes': 6000, 'max_tokens': 2048}, 'new card context not bound')
    require(contexts['old-control'] == {'mode': 'lesson', 'variant_id': 'transferable-lesson-v2',
        'cards': [protocol['old_card']], 'max_bytes': 6000, 'max_tokens': 2048}
        and protocol['old_card']['sha256'] == '3fbfa79d6d2f4a879529229932567f9b4c31f627cf2fea0a7e594676c09aafa9'
        and contexts['none-control'] == {'mode': 'none'}, 'old/NONE context differs')
    pool = protocol['source_pool']
    require(read_ref(pool) and pins.get(pool['path']) == pool['sha256'], 'source pool not frozen')
    precheck = values['reader_context_precheck']
    require(precheck.get('schema') == 'rsi-memory-v1.derived-laws-reader-context-precheck/v1'
        and precheck.get('status') == 'PASS' and precheck.get('cohort_id') == COHORT
        and precheck.get('source_audit') == spec['source_audit'], 'actual reader contexts not prechecked')
    expected_cards = {'new': provenance, 'old': protocol['old_card']}
    for label, provenance in expected_cards.items():
        cache = precheck['contexts'][label]
        manifest_ref = cache['manifest']
        manifest = read_ref(manifest_ref)
        require(pins.get(manifest_ref['path']) == manifest_ref['sha256']
            and manifest.get('public_task_sha256') == protocol['original_benchmark']['original_input_sha256']
            and manifest.get('assignment') == {'mode': 'lesson', 'variant_id': 'transferable-lesson-v2',
                'cards': [provenance], 'max_bytes': 6000, 'max_tokens': 2048}
            and manifest.get('resolved', {}).get('selection_status') == 'selected'
            and type(manifest['resolved'].get('body_bytes')) is int
            and 1 <= manifest['resolved']['body_bytes'] <= 6000
            and manifest.get('render', {}).get('selected_card_sha256s') == [provenance['sha256']],
            'new/old card not actually selected in public-query render')
        directory = str(Path(manifest_ref['path']).parent)
        for name, digest in manifest['files'].items():
            require(type(name) is str and Path(name).name == name and name not in ('.', '..')
                and pins.get(directory + '/' + name) == digest == sha(inside(directory + '/' + name)),
                'source admission/card/render/body cache not frozen')
        if label == 'old':
            require(all(manifest['resolved'].get(k) == value for k, value in
                protocol['old_render_baseline'].items()), 'old3fb default body/frame changed')
    require(precheck.get('none_context') == {'mode': 'none', 'body_bytes': 0, 'context_bytes': 0},
        'NONE must have no additional frame')

def require_reader_config(config, phase, protocol):
    require(phase in PHASE_COUNTS, 'unknown reader phase')
    require(config.get('schema') == 'rsi-memory-v1.stage-config/v1'
        and config.get('native_client') == 'codex01591-none-v1'
        and config.get('profile_id') == 'codex-sol61-medium-cli01591'
        and all(type(config.get(k)) is int for k in ('source_seconds', 'reader_seconds', 'idle_seconds', 'evaluation_seconds', 'source_attempts'))
        and (config.get('source_seconds'), config.get('reader_seconds'), config.get('idle_seconds'),
             config.get('evaluation_seconds'), config.get('source_attempts')) == (900, 900, 800, 120, 2)
        and not any(k in config for k in ('source_package', 'task_environment', 'capture_format', 'capture_strategy'))
        and config.get('source_trace', False) is False, 'wrong fixed900 native condition')
    require(config.get('agent_workflow') == protocol['agent_workflow']
        and config['agent_workflow']['workflow_id'] == WORKFLOW_ID
        and config.get('workflow_context') == protocol['workflow_contexts'][phase]
        and not any(k in config for k in ('agent_policy', 'none_prompt_rendering')),
        'lesson workflow or separately registered context differs')
    require(type(config['workflow_context']) is dict
        and config['workflow_context'].get('mode') == ('none' if phase == 'none-control' else 'lesson'),
        'phase context assignment differs')
    cells = config.get('cells')
    require(type(cells) is list and len(cells) == PHASE_COUNTS[phase]
        and len({c.get('cell_id') for c in cells}) == len(cells), 'finite assignment count differs')
    for cell in cells:
        require(cell.get('role') == 'calibration' and cell.get('arm') == 'none'
            and not any(k in cell for k in ('memory', 'memory_control'))
            and (cell.get('scenario_id'), cell.get('task_id')) ==
                ('swe-context-sympy-10', 'rel-19484'), 'assignment outside finite public/development scope')
    require(config['native_client_solver_lock'] == protocol['solver_lock'], 'original exact solver lock differs')
    require(config['agent_workflow'] == {'workflow_id': WORKFLOW_ID,
        'sha256': '31f8e48d1c6527b1d5653672c96658030b509e25b4a8302b614f58ec00157efd'},
        'original lesson workflow descriptor changed')
    require(config['stage'] == protocol['stages'][phase]
        and config['output'] == CAMPAIGN + '/' + phase + '-001', 'phase stage/output differs')


def require_fresh_output(output, record_dir, *, require_new_output=True, reserved=False):
    if require_new_output:
        require(not output.exists(), 'output already exists; no replacement')
    require(reserved or not record_dir.exists(), 'phase already reserved; no retry')


def verify(preflight_ref, *, reserved=False, require_new_output=True):
    pre = read_ref(preflight_ref)
    require(pre.get('schema') == 'rsi-memory-v1.public-challenge-preflight/v1'
        and pre.get('status') == 'FROZEN_READY' and pre.get('cohort_id') == COHORT
        and pre.get('held_out_admitted') is False, 'wrong finite frozen preflight')
    phase = pre.get('phase')
    require(phase in PHASE_COUNTS, 'unknown phase')
    pins = read_ref(pre['source_pins'])
    require(type(pins) is dict and bool(pins)
        and canonical(pins) == pre['source_pins_canonical_sha256'], 'source inventory changed')
    require(all(type(value) is str and re.fullmatch('[0-9a-f]{64}', value)
        and sha(inside(path)) == value for path, value in pins.items()), 'frozen source changed')
    require(pre['launcher'] == {'path': str(Path(__file__).resolve().relative_to(ROOT)),
        'sha256': sha(Path(__file__))}, 'launcher identity changed')
    for key in ('protocol', 'close_reader', 'observer', 'offline_validation', 'code_inventory', 'wall_clock_policy'):
        ref = pre[key]
        require(pins.get(ref['path']) == ref['sha256'] == sha(inside(ref['path'])),
            'unfrozen execution dependency')
    inventory = read_ref(pre['code_inventory'])
    require(type(inventory) is dict and REQUIRED_CODE <= set(inventory)
        and inventory == code_inventory()
        and all(pins.get(path) == digest for path, digest in inventory.items()),
        'code inventory coverage or bytes changed')
    require(pins.get(pre['launcher']['path']) == pre['launcher']['sha256'], 'launcher not frozen')
    require(all(path in pins and sha(inside(path)) == pins[path]
            and (not path.endswith('.py') or path in inventory) for path in REQUIRED_AUDITOR),
        'FIRST audit source or metadata not frozen')
    freeze = read_ref(pre['code_freeze'])
    require(freeze.get('schema') == 'rsi-memory-v1.public-challenge-code-freeze/v1'
        and freeze.get('status') == 'FROZEN' and freeze.get('cohort_id') == COHORT
        and freeze.get('source_pins') == pre['source_pins']
        and freeze.get('source_pins_canonical_sha256') == pre['source_pins_canonical_sha256']
        and freeze.get('code_inventory') == pre['code_inventory'], 'source freeze identity differs')
    protocol = read_ref(pre['protocol'])
    require(protocol.get('schema') == 'rsi-memory-v1.derived-laws-reader-protocol/v1'
        and protocol.get('status') == 'PROSPECTIVELY_REGISTERED'
        and protocol['cohort_id'] == COHORT and protocol['held_out_admitted'] is False
        and protocol['phase_counts'] == PHASE_COUNTS
        and all(type(v) is int for v in protocol['phase_counts'].values()), 'protocol changed scope')
    require(pre.get('observer') == protocol.get('clock_observer')
        and pre.get('wall_clock_policy') == protocol.get('wall_clock_policy'), 'reader clock witness/policy changed')
    require_source_inputs(protocol, pins)
    config = read_ref(pre['config'])
    require(protocol.get('configs', {}).get(phase) == pre['config'], 'phase config not prospectively registered')
    require(pins.get(pre['config']['path']) == pre['config']['sha256'], 'unfrozen config')
    require_reader_config(config, phase, protocol)
    read_ref(config['native_client_solver_lock'])
    require(pins.get(config['native_client_solver_lock']['path']) == config['native_client_solver_lock']['sha256'],
        'unfrozen solver lock')
    require(set(pre.get('prerequisites', {})) == set(DEPENDENCIES[phase]), 'phase prerequisites missing')
    for prior, ref in pre['prerequisites'].items():
        gate = read_ref(ref)
        require(gate.get('schema') == 'rsi-memory-v1.public-challenge-stage-gate/v1'
            and gate.get('phase') == prior and gate.get('cohort_id') == COHORT
            and gate.get('closed') is True and gate.get('source_pins_sha256') == pre['source_pins']['sha256']
            and type(gate.get('valid_quality_results')) is int
            and gate['valid_quality_results'] == PHASE_COUNTS[prior]
            and all(type(gate.get(k)) is int and gate[k] == 0
                    for k in ('infra_invalid', 'unknown', 'unstarted', 'retries_or_replacements')),
            'prior closed phase is incomplete or belongs to another cohort')
        audit = read_ref(gate['independent_audit'])
        require(audit.get('audit_source_sha256') == pins.get(CAMPAIGN + '/audit-preparation-001/audit_closed.py')
            and audit.get('expected_metadata_sha256') == pins.get(CAMPAIGN + '/audit-preparation-001/expected-metadata.json'),
            'prior FIRST belongs to another auditor implementation')
        clock = audit.get('wall_clock_observation', {})
        require(clock.get('status') == 'verified' and clock.get('observer') == protocol['clock_observer']
            and clock.get('policy') == protocol['wall_clock_policy']
            and type(audit.get('resources_sha256')) is str
            and re.fullmatch('[0-9a-f]{64}', audit['resources_sha256'])
            and clock.get('resources_sha256') == audit['resources_sha256']
            and audit['resources_sha256'] == sha(inside(str(Path(gate['launch']['path']).parent / 'resources.jsonl'))),
            'prior actual owned clock witness not proven')
        absence = read_ref(gate['absence'])
        owned_launch = read_ref(gate['launch'])
        report = read_ref(gate['strict_report'])
        prior_config = read_ref(protocol['configs'][prior])
        require(owned_launch.get('schema') == 'rsi-memory-v1.public-challenge-stage-launch/v1'
            and owned_launch.get('status') == 'STARTED' and owned_launch.get('cohort_id') == COHORT
            and owned_launch.get('phase') == prior and owned_launch.get('config') == gate['config']
            and owned_launch.get('source_pins') == pre['source_pins']
            and owned_launch.get('stage_root') == prior_config['output']
            and type(owned_launch.get('planned_cells')) is int
            and owned_launch['planned_cells'] == PHASE_COUNTS[prior]
            and owned_launch.get('replacement_or_retry') is False,
            'prior launch belongs to another phase or source')
        require(gate.get('config') == protocol['configs'][prior]
            and audit.get('schema') == 'rsi-memory-v1.public-challenge-stage-independent-audit/v1'
            and audit.get('phase') == prior and audit.get('cohort_id') == COHORT
            and audit.get('source_pins_sha256') == pre['source_pins']['sha256']
            and audit.get('config_sha256') == gate['config']['sha256']
            and audit.get('strict_report_sha256') == gate['strict_report']['sha256']
            and audit.get('launch_sha256') == gate['launch']['sha256']
            and audit.get('absence_sha256') == gate['absence']['sha256']
            and all(audit.get('closed_files', {}).get(role) == gate[gate_role]
                for role, gate_role in (('config', 'config'), ('report', 'strict_report'),
                                       ('launch', 'launch'), ('absence', 'absence'))),
            'prior audit references another config or closed evidence')
        require(absence.get('schema') == 'rsi-memory-v1.public-challenge-owned-absence/v1'
            and absence.get('phase') == prior and absence.get('cohort_id') == COHORT
            and absence.get('source_pins') == pre['source_pins']
            and absence.get('launch') == gate['launch'] and absence.get('source_pins_unchanged') is True,
            'prior absence belongs to another launch or source')
        require(absence.get('terminal_sha256') == sha(inside(prior_config['output'] + '/terminal.json'))
            and absence.get('cells_sha256') == sha(inside(prior_config['output'] + '/cells.json')),
            'prior absence is not bound to the actual terminal and cell records')
        require(audit.get('status') == 'PASS' and audit.get('issues') == []
            and absence.get('status') == 'PASS' and absence.get('all_owned_absent') is True
            and report.get('terminal_status') == 'finished' and report.get('issues') == []
            and type(report.get('assigned_count')) is int and report['assigned_count'] == PHASE_COUNTS[prior],
            'prior integrity or exact absence not proven')
        rows = audit.get('cells')
        raw_cells = json.loads(inside(prior_config['output'] + '/cells.json').read_bytes())
        records = report.get('records')
        require(type(rows) is list and len(rows) == PHASE_COUNTS[prior]
            and {r.get('cell_id') for r in rows} == {c['cell_id'] for c in prior_config['cells']}
            and len({r.get('run_id') for r in rows}) == len(rows)
            and all(r.get('started') is True and r.get('valid_quality_result') is True and r.get('cleanup_proven') is True
                    and type(r.get('run_id')) is str and re.fullmatch('mp2-[0-9a-f]{10}-[0-9a-f]{12}', r['run_id'])
                    and all(type(r.get(k)) is str and bool(r[k].strip())
                            for k in ('agent_session_id', 'attempt_id', 'evaluation_id'))
                    and type(r.get('target_pass')) is bool and type(r.get('regression_pass')) is bool
                    for r in rows), 'prior raw audited cells are incomplete')
        require(type(raw_cells) is list and len(raw_cells) == len(rows)
            and type(records) is list and len(records) == len(rows)
            and {r['run_id'] for r in rows} == set(absence.get('run_ids', []))
            and {r['cell_id']: r['run_id'] for r in rows} == {r.get('cell_id'): r.get('run_id') for r in raw_cells}
            == {r.get('cell_id'): r.get('runtime_run_id') for r in records},
            'prior audited run identities differ from absence, raw cells, or report')
        for key, expected in (('planned', len(rows)), ('actual_started', len(rows)),
                ('valid_quality_results', len(rows)), ('target_passes', sum(r['target_pass'] for r in rows)),
                ('regression_passes', sum(r['regression_pass'] for r in rows)), ('cleanup_passes', len(rows)),
                ('infra_invalid', 0), ('unknown', 0), ('unstarted', 0)):
            require(type(audit.get(key)) is int and audit[key] == expected, 'prior audit count disagrees with its cells')
        require(type(audit.get('mechanism_eligible_count')) is int
            and audit['mechanism_eligible_count'] == sum(r.get('mechanism_eligible') is True for r in rows),
            'prior mechanism count disagrees with its cells')
        require(all(all(r.get(k) is True for k in ('strict_main_cell_proof_pass',
            'native_typed_close_pass', 'paired_native_host_chain_pass')) for r in rows),
            'prior actual workflow proof not complete')
        if phase == 'confirm' and prior == 'candidate':
            require(gate.get('all_target_regression_cleanup_mechanism_proof_pass') is True,
                'qualification or candidate stability gate not met')
            require(all(r['target_pass'] and r['regression_pass'] and r.get('mechanism_eligible') is True
                        for r in rows) and type(audit.get('mechanism_eligible_count')) is int
                    and audit['mechanism_eligible_count'] == len(rows), 'audited stability or mechanism gate not met')
            require(all(r.get('selected_new_card_context_proven') is True for r in rows),
                'new-card confirmation requires actual selected-context proof')
    output = inside(config['output'], existing=False)
    require(config['output'] == CAMPAIGN + '/' + phase + '-001', 'output identity differs')
    record_dir = inside(CAMPAIGN + '/launch-records/' + phase + '-001', existing=False)
    require_fresh_output(output, record_dir, require_new_output=require_new_output, reserved=reserved)
    return pre, config, output, record_dir


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight', required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    preflight_ref = {'path': args.preflight, 'sha256': args.sha256}
    pre, config, output, record_dir = verify(preflight_ref)
    if args.verify_only:
        print(json.dumps({'status': 'VERIFIED_ONLY', 'phase': pre['phase'], 'processes_started': 0,
            'files_created': 0, 'native_gates': 'NOT_RUN_EXISTING_RUNTIME_GATES_REQUIRED'})); return
    record_dir.parent.mkdir(exist_ok=True)
    record_dir.mkdir(exist_ok=False)
    ledger_fd = os.open(record_dir.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(ledger_fd)
    finally:
        os.close(ledger_fd)
    reservation = {'schema': 'rsi-memory-v1.public-challenge-stage-launch/v1',
        'status': 'RESERVED_NO_RETRY', 'cohort_id': COHORT, 'phase': pre['phase'],
        'recorded_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'recorded_at_monotonic_seconds': time.monotonic(),
        'preflight': preflight_ref, 'config': pre['config'], 'source_pins': pre['source_pins'],
        'stage': config['stage'], 'stage_root': config['output'], 'planned_cells': len(config['cells']),
        'close_reader': pre['close_reader'], 'observer': pre['observer'],
        'replacement_or_retry': False}
    write_new(record_dir / 'reservation.json', reservation)
    verify(preflight_ref, reserved=True)
    env = dict(os.environ)
    for key in ('PYTHONOPTIMIZE', 'AML_RSI_NATIVE_WIRE', 'DOCKER_CONTEXT'):
        env.pop(key, None)
    env.update(PYTHONPATH='src:.', PYTHONDONTWRITEBYTECODE='1',
        DOCKER_HOST=f"unix://{Path.home() / '.docker/run/docker.sock'}")
    with (record_dir / 'worker.log').open('xb') as log:
        worker = subprocess.Popen([str(ROOT / '.venv/bin/python'), '-B', '-m',
            'tools.rsi_memory_study.run_stage', str(inside(pre['config']['path']))],
            cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True)
    write_new(record_dir / 'worker-started.json', {'worker_pid': worker.pid})
    with (record_dir / 'keepawake.log').open('xb') as log:
        keeper = subprocess.Popen(['/usr/bin/caffeinate', '-i', '-w', str(worker.pid)],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    write_new(record_dir / 'keepawake-started.json', {'keepawake_pid': keeper.pid})
    with (record_dir / 'observer.log').open('xb') as log:
        observer = subprocess.Popen([str(ROOT / '.venv/bin/python'), '-B', str(inside(pre['observer']['path'])),
            str(output), str(worker.pid), str(record_dir / 'resources.jsonl')], cwd=ROOT, env=env,
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    write_new(record_dir / 'observer-started.json', {'observer_pid': observer.pid})
    started = {**reservation, 'status': 'STARTED', 'worker_pid': worker.pid,
        'keepawake_pid': keeper.pid, 'observer_pid': observer.pid,
        'reservation_sha256': sha(record_dir / 'reservation.json')}
    write_new(record_dir / 'started.json', started)
    print(json.dumps({'status': 'STARTED', 'phase': pre['phase'], 'worker_pid': worker.pid,
        'keepawake_pid': keeper.pid, 'observer_pid': observer.pid,
        'launch_path': str((record_dir / 'started.json').relative_to(ROOT)),
        'launch_sha256': sha(record_dir / 'started.json')}))


if __name__ == '__main__':
    main()
