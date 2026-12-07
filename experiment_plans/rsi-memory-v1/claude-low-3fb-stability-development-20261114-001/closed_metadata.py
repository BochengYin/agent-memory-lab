"""Closed metadata only. Default preview; exclusive derived writes, no actor launch.

Run only after copying the reviewed plan into its prospective project path and
after root freezes the new cohort. This file never runs the independent audit.
"""
import sys
sys.dont_write_bytecode = True
from pathlib import Path
import argparse
import datetime
import hashlib
import json
import os

import claude_lesson_stage_support as support

ROOT, COHORT, CAMPAIGN, PLAN = support.ROOT, support.COHORT, support.CAMPAIGN, support.PLAN
PRIVATE_AUDIT = Path('/private/tmp/aml-claude-low-3fb-stability-independent-audit-preparation-20261114-001')
DEPENDENCIES = {'qualification': (), 'screen': ('qualification',),
                'confirm': ('qualification', 'screen')}
OWNER_SCHEMA = 'rsi-memory-v1.claude-lesson-audit-owner-ready/v1'
LEDGER_SCHEMA = 'rsi-memory-v1.claude-lesson-first-audit-start/v1'


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + '\n').encode()


def raw_ref(relative, expected=None):
    path = support.inside(relative)
    digest = support.sha(path)
    support.require(expected is None or digest == expected, 'explicit actual SHA differs')
    return {'path': relative, 'sha256': digest}


def exact_ref(value):
    support.require(type(value) is dict and set(value) == {'path', 'sha256'}
                    and support.hexsha(value['sha256']), 'exact raw file reference required')
    return support.read_pinned(value['path'], value['sha256'])


def output_new(relative, raw, commit):
    path = support.inside(relative, existing=False)
    support.require(not path.exists(), 'output exists; never overwrite, replace or rerun')
    if commit:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'wb', closefd=False) as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(fd)
        finally:
            os.close(fd)
        support.fsync_directory(path.parent)
    return {'path': relative, 'sha256': hashlib.sha256(raw).hexdigest()}


def base(args):
    relative = CAMPAIGN + '/qualification-preflight-001.json'
    support.require(args.base_preflight == relative, 'exact own qualification preflight required')
    pre = exact_ref(raw_ref(relative, args.base_preflight_sha256))
    support.require(pre.get('schema') == support.PREFLIGHT_SCHEMA
                    and pre.get('cohort_id') == COHORT and pre.get('phase') == 'qualification'
                    and pre.get('status') == 'PASS', 'wrong sealed base preflight')
    return pre


def phase_refs(args):
    initial = base(args)
    phase = args.phase
    pre_ref = raw_ref(CAMPAIGN + '/' + phase + '-preflight-001.json')
    pre = exact_ref(pre_ref)
    ref = initial['stage_configs'][phase]
    source = initial['source_pins']
    support.require(pre.get('source_pins') == source and pre.get('protocol') == initial['protocol']
                    and pre.get('code_freeze') == initial['code_freeze']
                    and pre.get('stage_configs') == initial['stage_configs']
                    and pre.get('prior_source_window_closure') == initial['prior_source_window_closure'],
                    'phase changed its frozen base condition')
    _, config, _, actual_phase = support.verify_preflight_value(
        pre, ref['path'], ref['sha256'], source['path'], source['sha256'],
        output_must_be_new=False, reservation_exists=True)
    support.require(actual_phase == phase, 'selected phase identity differs')
    refs = {'protocol': initial['protocol'],
            'source_pins': {'path': source['path'], 'sha256': source['sha256']},
            'code_freeze': initial['code_freeze'], 'config': ref, 'preflight': pre_ref,
            'launch': raw_ref(CAMPAIGN + '/launch-records/' + phase + '-001/started.json',
                              getattr(args, 'launch_sha256', None)),
            'absence': raw_ref(CAMPAIGN + '/launch-records/' + phase + '-001/absence-pass.json',
                               getattr(args, 'absence_sha256', None)),
            'report': raw_ref(CAMPAIGN + '/reports/' + phase + '-001/stage.json',
                              getattr(args, 'report_sha256', None))}
    for prior in DEPENDENCIES[phase]:
        refs[prior + '_gate'] = raw_ref(CAMPAIGN + '/' + prior + '-gate-001.json')
        refs[prior + '_audit'] = raw_ref(CAMPAIGN + '/' + prior + '-independent-audit-001.json')
    return initial, config, refs


def closed(config, refs, phase):
    launch, absence, report = (exact_ref(refs[key]) for key in ('launch', 'absence', 'report'))
    count = support.COUNTS[phase]
    terminal_ref = raw_ref(config['output'] + '/terminal.json')
    terminal = exact_ref(terminal_ref)
    path = support.inside(config['output'] + '/cells.json', existing=False)
    cells_ref = raw_ref(config['output'] + '/cells.json') if path.exists() else None
    cells = exact_ref(cells_ref) if cells_ref else []
    support.require(type(cells) is list and len(cells) <= count
                    and all(type(row) is dict and row.get('status') != 'running' for row in cells),
                    'malformed or running actual cells')
    planned = [row['cell_id'] for row in config['cells']]
    support.require(len({row.get('cell_id') for row in cells}) == len(cells)
                    and all(row.get('cell_id') in planned and row.get('stage') == config['stage'] for row in cells),
                    'raw cells differ from prospective assignments')
    support.require(terminal.get('status') in ('finished', 'stopped')
                    and report.get('terminal_status') == terminal['status']
                    and type(terminal.get('recorded_cells')) is int
                    and terminal['recorded_cells'] == len(cells)
                    and type(terminal.get('completed_cells')) is int
                    and 0 <= terminal['completed_cells'] <= len(cells), 'whole stage not closed')
    support.require(terminal['status'] != 'finished' or len(cells) == count,
                    'finished stage omitted assignments')
    support.require(type(report.get('assigned_count')) is int and report['assigned_count'] == count
                    and type(report.get('records')) is list and len(report['records']) == count,
                    'strict report omitted planned failures/unstarted rows')
    support.require(launch.get('schema') == 'rsi-memory-v1.claude-lesson-stage-started/v1'
                    and launch.get('status') == 'STARTED' and launch.get('cohort_id') == COHORT
                    and launch.get('phase') == phase and launch.get('config') == refs['config']['path']
                    and launch.get('config_sha256') == refs['config']['sha256']
                    and launch.get('preflight') == refs['preflight']['path']
                    and launch.get('preflight_sha256') == refs['preflight']['sha256']
                    and launch.get('source_pins') == refs['source_pins']['path']
                    and launch.get('source_pins_sha256') == refs['source_pins']['sha256']
                    and launch.get('stage_root') == config['output']
                    and type(launch.get('planned_cells')) is int and launch['planned_cells'] == count
                    and launch.get('replacement_or_retry') is False, 'closed launch belongs elsewhere')
    support.require(absence.get('schema') == support.ABSENCE_SCHEMA
                    and absence.get('status') == 'PASS' and absence.get('cohort_id') == COHORT
                    and absence.get('phase') == phase
                    and absence.get('launch_record') == refs['launch']['path']
                    and absence.get('launch_record_sha256') == refs['launch']['sha256']
                    and absence.get('source_pins_canonical_sha256') == support.canonical(exact_ref(refs['source_pins']))
                    and absence.get('terminal_sha256') == terminal_ref['sha256']
                    and absence.get('cells_sha256') == (cells_ref['sha256'] if cells_ref else None)
                    and all(absence.get(key) is True for key in ('all_owned_absent', 'source_pins_unchanged',
                        'implementation_manifest_unchanged', 'no_cleanup_mutations', 'no_actor_provider_started')),
                    'exact owned absence not proven')
    support.require(absence.get('run_ids') == [row['run_id'] for row in cells if row.get('run_id') is not None],
                    'absence omitted an actual run')
    clock=support.closed_clock_witness(launch,config)
    support.require(absence.get('resources_sha256')==clock.get('resources_sha256')
                    and absence.get('wall_clock_policy')==support.CLOCK_POLICY_REF, 'closed clock witness bytes changed')
    return terminal,clock


def owner_ready(args):
    initial, config, refs = phase_refs(args)
    closed(config, refs, args.phase)
    value = {'schema': OWNER_SCHEMA, 'cohort_id': COHORT, 'phase': args.phase,
             'ready': True, 'owner_whole_terminal_and_owned_absence_confirmed': True,
             'closed_files': refs}
    return [output_new(CAMPAIGN + '/' + args.phase + '-owner-ready-001.json', encoded(value), args.commit)]


def private_first(path, expected, phase, ledger=False):
    wanted = PRIVATE_AUDIT / (phase + ('-first-started.json' if ledger else '-audit.json'))
    actual = Path(path)
    support.require(actual == wanted and actual.is_file() and not actual.is_symlink()
                    and all(not part.is_symlink() for part in actual.parents)
                    and actual.stat().st_size <= 16777216 and support.hexsha(expected),
                    'exact bounded private FIRST path/SHA required')
    raw = actual.read_bytes()
    support.require(hashlib.sha256(raw).hexdigest() == expected, 'actual FIRST bytes differ')
    return raw, json.loads(raw)


def audit_gate(args):
    initial, config, refs = phase_refs(args)
    terminal,clock = closed(config, refs, args.phase)
    owner_ref = raw_ref(CAMPAIGN + '/' + args.phase + '-owner-ready-001.json')
    owner = exact_ref(owner_ref)
    support.require(owner.get('schema') == OWNER_SCHEMA and owner.get('cohort_id') == COHORT
                    and owner.get('phase') == args.phase and owner.get('ready') is True
                    and owner.get('owner_whole_terminal_and_owned_absence_confirmed') is True
                    and owner.get('closed_files') == refs, 'owner-ready inputs changed')
    audit_raw, audit = private_first(args.audit_path, args.audit_sha256, args.phase)
    ledger_raw, ledger = private_first(args.ledger_path, args.ledger_sha256, args.phase, True)
    support.require(ledger.get('schema') == LEDGER_SCHEMA and ledger.get('phase') == args.phase
                    and ledger.get('cohort_id') == COHORT and ledger.get('owner_ready_sha256') == owner_ref['sha256']
                    and ledger.get('closed_files') == refs, 'FIRST ledger belongs to another authorization')
    support.require(audit.get('schema') == support.AUDIT_SCHEMA and audit.get('cohort_id') == COHORT
                    and audit.get('phase') == args.phase and audit.get('owner_ready_sha256') == owner_ref['sha256']
                    and audit.get('closed_files') == refs and audit.get('status') in ('PASS', 'BLOCKED')
                    and type(audit.get('issues')) is list and type(audit.get('accepted')) is bool,
                    'FIRST audit header differs')
    for role, field in (('config', 'config_sha256'), ('source_pins', 'source_pins_sha256'),
                        ('report', 'strict_report_sha256'), ('launch', 'launch_sha256'), ('absence', 'absence_sha256')):
        support.require(audit.get(field) == refs[role]['sha256'], 'FIRST closed raw SHA differs')
    support.require(audit.get('source_pins_canonical_sha256') == initial['source_pins']['canonical_sha256']
                    and audit.get('audit_source_sha256') == support.sha(support.inside(CAMPAIGN + '/audit-preparation-001/audit_closed.py'))
                    and audit.get('expected_metadata_sha256') == support.sha(support.inside(CAMPAIGN + '/audit-preparation-001/expected-metadata.json')),
                    'FIRST frozen implementation/expectations differ')
    rows = audit.get('cells')
    support.require(type(rows) is list and len(rows) == support.COUNTS[args.phase]
                    and all(type(row) is dict for row in rows)
                    and [row.get('cell_id') for row in rows] == [row['cell_id'] for row in config['cells']],
                    'FIRST omitted or reordered planned rows')
    counts = {'planned': len(rows), 'actual_started': sum(row.get('started') is True for row in rows),
              'valid_quality_results': sum(row.get('valid_quality_result') is True for row in rows),
              'infra_invalid': sum(row.get('classification') == 'infra_invalid' for row in rows),
              'unknown': sum(row.get('classification') == 'unknown' or row.get('started') is True
                  and row.get('valid_quality_result') is not True and row.get('classification') != 'infra_invalid' for row in rows),
              'unstarted': sum(row.get('started') is False for row in rows),
              'target_passes': sum(row.get('target_pass') is True for row in rows),
              'regression_passes': sum(row.get('regression_pass') is True for row in rows),
              'cleanup_passes': sum(row.get('cleanup_proven') is True for row in rows)}
    support.require(all(type(audit.get(key)) is int and audit[key] == value for key, value in counts.items() if key != 'cleanup_passes'),
                    'FIRST counters differ from untouched raw rows')
    def proof(value):
        return type(value) is dict and bool(value) and all(item is True for item in value.values())
    proof_valid = proof(audit.get('checks')) and all(proof(row.get('checks')) and proof(row.get('render_checks'))
        and all(row.get(key) is True for key in ('strict_main_cell_proof_pass',
            'native_typed_close_pass', 'paired_native_messages_chain_pass')) for row in rows)
    valid = (audit['status'] == 'PASS' and audit['issues'] == [] and proof_valid
        and counts['valid_quality_results'] == len(rows) and terminal['status'] == 'finished'
        and clock.get('status') == 'verified'
        and audit.get('wall_clock_observation',{}).get('status') == 'verified'
        and audit['wall_clock_observation'].get('resources_sha256') == clock['resources_sha256']
        and audit['wall_clock_observation'].get('policy') == support.CLOCK_POLICY_REF
        and all(row.get('started') is row.get('cleanup_proven') is True for row in rows))
    safe_rows = rows if args.phase != 'screen' else [row for assignment, row in zip(config['cells'], rows)
                                                       if assignment['arm'] == 'matched']
    eligible = valid and all(row.get('target_pass') is row.get('regression_pass') is True for row in safe_rows)
    none = sum(row.get('target_pass') is True for assignment, row in zip(config['cells'], rows) if assignment['arm'] == 'none')
    positive = sum(row.get('target_pass') is True for assignment, row in zip(config['cells'], rows) if assignment['arm'] == 'matched'
                   and not (args.phase == 'qualification' and assignment['cell_id'].endswith('zero-r1')))
    support.require(type(audit.get('v2_target_passes')) is int and audit['v2_target_passes'] == positive
                    and type(audit.get('none_target_passes')) is int and audit['none_target_passes'] == none
                    and (args.phase != 'screen' or type(audit.get('actual_target_gain')) is int
                        and audit['actual_target_gain'] == positive - none), 'FIRST arm counts differ')
    if audit['status'] == 'PASS':
        support.require(audit['accepted'] is eligible, 'FIRST stability acceptance differs from actual rows')
    destinations = [CAMPAIGN + '/' + args.phase + '-independent-audit-001.json',
                    CAMPAIGN + '/' + args.phase + '-independent-audit-start-001.json',
                    CAMPAIGN + '/' + args.phase + '-gate-001.json']
    support.require(all(not support.inside(path, existing=False).exists() for path in destinations),
                    'archived FIRST/gate exists; do not retry or replace')
    gate = {'schema': support.GATE_SCHEMA, 'status': 'PASS' if eligible else 'FAIL',
            'cohort_id': COHORT, 'phase': args.phase, 'closed': True,
            'source_pins_sha256': refs['source_pins']['sha256'],
            'source_pins_canonical_sha256': audit['source_pins_canonical_sha256'],
            'config': refs['config'], 'planned': counts['planned'], 'started': counts['actual_started'],
            **{key: value for key, value in counts.items() if key not in ('planned', 'actual_started')},
            'retries_or_replacements': 0, 'native_gate_bypassed': False,
            'relative_gain_required': False, 'v2_target_passes': positive, 'none_target_passes': none,
            'actual_target_gain': positive - none if args.phase == 'screen' else None,
            'stability_screen_pass': eligible if args.phase == 'screen' else None,
            'stable_reader_accepted': eligible if args.phase == 'confirm' else False,
            'positive_fresh_confirm_count': positive if args.phase == 'confirm' else 0,
            'historical_results_pooled': False, 'wall_clock_observation': clock, 'cells': rows,
            'strict_report': refs['report'], 'launch': refs['launch'], 'absence': refs['absence'],
            'independent_audit': {'path': destinations[0], 'sha256': args.audit_sha256},
            'independent_audit_start': {'path': destinations[1], 'sha256': args.ledger_sha256},
            'recorded_at_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'scope': 'New cohort stability gate, not relative-memory-efficacy promotion. Raw FIRST rows unchanged; historical3 never count.'}
    return [output_new(destinations[0], audit_raw, args.commit),
            output_new(destinations[1], ledger_raw, args.commit),
            output_new(destinations[2], encoded(gate), args.commit)]


def next_preflight(args):
    initial = base(args)
    phase = args.phase
    support.require(phase in ('screen', 'confirm'), 'qualification preflight is root-sealed, not derived')
    pre = json.loads(json.dumps(initial))
    pre.update(phase=phase, prerequisites={prior: raw_ref(CAMPAIGN + '/' + prior + '-gate-001.json')
                                        for prior in DEPENDENCIES[phase]})
    ref = pre['stage_configs'][phase]
    source = pre['source_pins']
    support.verify_preflight_value(pre, ref['path'], ref['sha256'], source['path'], source['sha256'])
    return [output_new(CAMPAIGN + '/' + phase + '-preflight-001.json', encoded(pre), args.commit)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-preflight', required=True)
    parser.add_argument('--base-preflight-sha256', required=True)
    sub = parser.add_subparsers(dest='action', required=True)
    for name in ('owner-ready', 'archive-audit-gate', 'next-preflight'):
        command = sub.add_parser(name)
        command.add_argument('--phase', choices=tuple(support.COUNTS), required=True)
        command.add_argument('--commit', action='store_true')
        if name == 'owner-ready':
            for key in ('report', 'absence', 'launch'):
                command.add_argument('--' + key + '-sha256', required=True)
        if name == 'archive-audit-gate':
            for key in ('audit-path', 'audit-sha256', 'ledger-path', 'ledger-sha256'):
                command.add_argument('--' + key, required=True)
    args = parser.parse_args()
    result = owner_ready(args) if args.action == 'owner-ready' else audit_gate(args) \
        if args.action == 'archive-audit-gate' else next_preflight(args)
    print(json.dumps({'status': 'WRITTEN' if args.commit else 'PREVIEW_NO_WRITES', 'action': args.action,
                      'phase': args.phase, 'outputs': result, 'processes_started': 0,
                      'actor_provider_calls': 0, 'project_source_modified': False}, sort_keys=True))


if __name__ == '__main__':
    main()
