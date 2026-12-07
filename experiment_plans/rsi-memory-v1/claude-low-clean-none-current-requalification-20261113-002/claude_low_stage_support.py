"""Draft current-cohort CLAUDE LOW utilities. Stdlib only; no native gate replacement."""
from pathlib import Path
import datetime
import hashlib
import json
import os
import re

ROOT = Path(__file__).resolve().parents[3]
COHORT = 'claude-low-clean-current-implementation-cohort-20261113-002'
CAMPAIGN = 'artifacts/rsi-memory-v1/claude-low-clean-none-current-requalification-20261113-002'
PREFLIGHT_SCHEMA = 'rsi-memory-v1.claude-low-clean-stage-preflight/v1'
POLICY = {'policy_id': 'generic-contract-contrasts-v1', 'sha256': 'fbf51944d2bb4417d73c423f122ca8713c981a235d5e6c1d3ac61647840a698d'}
RENDER = {'rendering_id': 'clean-none-context-v1', 'sha256': '5c5244e3d4d658bcfeadb9fe8f547a63140c4e607c1b435857c18a4701182eaf'}
MODEL_PARAMETERS = {'effort': 'low', 'max_tokens': 32000, 'thinking_type': 'adaptive'}
IMAGE = 'sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41'
IMAGE_LOCK = {'path': 'artifacts/rsi-memory-v1/solver-calibration-20261108-v4-claude-medium-budget900/sonnet5-medium-screen-001/solver-image.lock.json', 'sha256': '0ce39e8ceec2df547f63894791c096221d73a793f9e7b4bdb59fb8b757977f0e'}
DESCRIPTOR = {'path': 'artifacts/rsi-memory-v1/discovery/task-candidates-sign-abs-development-001.json', 'sha256': '4f73b1df72f185187281f179092832ecfe587369eb378044adc6e6f3108af814'}
HELPERS = tuple('tools/rsi_memory_study/' + p for p in ('run_stage.py','profiles.py','diagnostics.py','source_evidence.py','source_trace.py','mechanisms.py'))
LIMITS = {'reader_seconds':900,'idle_seconds':800,'evaluation_seconds':120,'source_attempts_unused':2,'target_max_attempts':1,'max_provider_requests_per_attempt':100,'max_concurrent_provider_requests':4,'max_native_processes_per_cell':1}
SEMANTICS = {'authoritative_guard_assets_sha256': 'e198084ffc9f0739189215329d730598807b55f00d297e0eb741ca7a2f6ffc78', 'evaluator_configuration_sha256': '168f5a0411cf8ce663b543015f4fceac98c54cbb81978d6da2552285a3a67a70', 'evaluator_id': 'swebench', 'evaluator_runtime_sha256': '6fcaa60b8e0bf8516f65723a6455b99cb5343ac351699a2f411b8e6370ed0d6c', 'invocation_plan_sha256': '2dce0b905c7621b799e8e4dc2a9a934faaedbd2112e81fad13c5b040c02ac4ab'}


def require(value, message):
    if not value:
        raise ValueError(message)

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()

def inside(relative, *, existing=True):
    require(type(relative) is str and relative and not Path(relative).is_absolute()
        and Path(relative).as_posix() == relative and '..' not in Path(relative).parts,
        'unsafe relative path')
    path = ROOT / relative
    require(path.resolve().is_relative_to(ROOT), 'path escapes project')
    for current in (path, *path.parents):
        if current == ROOT:
            break
        require(not current.is_symlink(), 'symlink in owned path')
    if existing:
        require(path.is_file() and path.stat().st_size <= 16777216, 'bounded file required')
    return path

def read_pinned(relative, digest):
    require(type(digest) is str and re.fullmatch(r'[0-9a-f]{64}', digest), 'invalid hash')
    path = inside(relative)
    require(sha(path) == digest, 'pinned file changed')
    return json.loads(path.read_bytes())

def implementation_manifest():
    # Exact selected inventory used by memory_probe_application, without import.
    package = ROOT / 'src/agent_memory_lab'
    files = set((package / 'experiment_orchestrator').glob('memory_probe*.py'))
    files.update((package / 'experiment_orchestrator').glob('pandas_*.py'))
    files.update(package / name for name in (
        'execution/learning_production_source.py', 'implementations/execution/docker.py',
        'implementations/execution/production_docker.py', 'models/learning_production.py',
        'implementations/agents/codex/learning_declared_gateway.py',
        'implementations/agents/claude_code/learning_declared_gateway.py'))
    return {'schema_version': 'memory-probe-local-implementation-v1',
        'scope': 'Selected local Python modules; not canonical learning-v1 admission.',
        'source_archive': 'implementation-source',
        'files': {p.relative_to(package).as_posix(): sha(p) for p in sorted(files)}}

def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def write_new(path, value):
    raw = (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2,
                      allow_nan=False) + '\n').encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb', closefd=False) as stream:
            stream.write(raw); stream.flush(); os.fsync(fd)
    finally:
        os.close(fd)
    fsync_directory(path.parent)

def pinned_item(item):
    require(type(item) is dict and set(item) == {'path', 'sha256'}, 'exact pinned item required')
    return read_pinned(item['path'], item['sha256'])


def lane_for_config(config):
    for lane, count in (('screen', 3), ('confirm', 5)):
        if config.get('stage') == 'stage2-claude-low-clean-current-' + lane + '-002':
            require(config.get('output') == CAMPAIGN + '/' + lane + '-001', 'wrong new cohort output')
            require(type(config.get('cells')) is list and len(config['cells']) == count, 'wrong finite stage cap')
            expected_keys = {'cell_id','scenario_id','task_id','family','role','arm','repetition'}
            for i, row in enumerate(config['cells'], 1):
                require(type(row) is dict and set(row) == expected_keys
                    and row['cell_id'] == 'claude-low-clean-current2-' + lane + '-r' + str(i)
                    and row['scenario_id'] == 'swe-context-sympy-10' and row['task_id'] == 'rel-19484'
                    and row['family'] == 'sympy-sign-abs-reader-capability'
                    and row['role'] == 'calibration' and row['arm'] == 'none'
                    and type(row['repetition']) is int and row['repetition'] == i,
                    'only exact original benchmark NONE cells are admitted')
            return lane
    raise ValueError('unknown stage; no synthetic or expanded scope')


def verify_config(config, protocol_sha):
    keys = {'schema','source_seconds','reader_seconds','source_attempts','evaluation_seconds',
            'declared_edges','stage','output','profile_id','idle_seconds','purpose','cells',
            'agent_policy','none_prompt_rendering'}
    require(type(config) is dict and set(config) == keys, 'unexpected config keys; native client fields must be OMITTED')
    require('native_client' not in config and 'native_client_solver_lock' not in config, 'both native client fields must be omitted, not null')
    require(config['schema'] == 'rsi-memory-v1.stage-config/v1' and config['profile_id'] == 'claude-sonnet5-low'
        and config['agent_policy'] == POLICY and config['none_prompt_rendering'] == RENDER
        and config['declared_edges'] == DESCRIPTOR, 'profile/policy/render/descriptor differs')
    require(all(type(config[k]) is int for k in ('source_seconds','reader_seconds','source_attempts','evaluation_seconds','idle_seconds'))
        and (config['source_seconds'], config['reader_seconds'], config['idle_seconds'], config['evaluation_seconds'], config['source_attempts'])
        == (900,900,800,120,2), 'exact900/800/120/source2unused required')
    require(type(config['purpose']) is str and protocol_sha in config['purpose']
        and 'DRAFT_NOT_ADMITTED' not in config['purpose'] and 'Replace this purpose' not in config['purpose'],
        'final purpose must bind frozen protocol; draft not admitted')
    return lane_for_config(config)


def verify_screen_gate(preflight, pins, expected_screen):
    gate = pinned_item(preflight['screen_gate'])
    require(gate.get('schema') == 'rsi-memory-v1.claude-low-clean-screen-qualification/v1'
        and gate.get('status') == 'PASS' and gate.get('cohort_id') == COHORT
        and gate.get('current_source_pins_sha256') == preflight['source_pins']['sha256']
        and gate.get('current_source_pins_canonical_sha256') == canonical(pins)
        and gate.get('screen_config') == expected_screen
        and gate.get('planned') == gate.get('started') == gate.get('valid_quality_results') == 3
        and gate.get('infra_invalid') == gate.get('unknown') == gate.get('unstarted') == 0
        and gate.get('retries_or_replacements') == 0 and gate.get('native_gate_bypassed') is False,
        'confirm needs own fresh current-cohort3/3safe; history cannot unlock it')
    report = pinned_item(gate['strict_report'])
    independent = pinned_item(gate['independent_audit'])
    absence = pinned_item(gate['absence'])
    launch = pinned_item(gate['launch'])
    require(independent.get('status') == 'PASS' and independent.get('issues') == []
        and absence.get('schema') == 'rsi-memory-v1.claude-low-clean-stage-owned-absence/v1'
        and absence.get('status') == 'PASS' and absence.get('all_owned_absent') is True
        and absence.get('source_pins_unchanged') is True and absence.get('implementation_manifest_unchanged') is True
        and absence.get('source_pins_canonical_sha256') == canonical(pins)
        and absence.get('launch_record_sha256') == gate['launch']['sha256']
        and launch.get('cohort_id') == COHORT and launch.get('lane') == 'screen'
        and launch.get('config_sha256') == expected_screen['sha256']
        and launch.get('source_pins_sha256') == preflight['source_pins']['sha256'],
        'screen closure/independent proof or same-cohort join missing')
    # This root-issued receipt composes the unchanged strict calibration report; it is not agent prose.
    records = gate.get('cells')
    require(type(records) is list and len(records) == 3, 'three real screen rows required')
    ids = {key: [] for key in ('run_id','agent_session_id','attempt_id','evaluation_id')}
    for i, row in enumerate(records, 1):
        require(row.get('cell_id') == 'claude-low-clean-current2-screen-r' + str(i)
            and all(row.get(k) is True for k in ('target_pass','regression_pass','cleanup_proven',
                'strict_main_cell_proof_pass','native_typed_close_pass','policy_render_argument_chain_pass'))
            and row.get('model') == 'claude-sonnet-5' and row.get('parameters') == MODEL_PARAMETERS
            and row.get('fixed_evaluation_semantic_commitment') == SEMANTICS,
            'unsafe/unknown/wrong-wire screen row cannot unlock confirm')
        for key in ids:
            value = row.get(key)
            require(type(value) is str and value, 'missing real logical screen identity')
            ids[key].append(value)
    require(all(len(values) == len(set(values)) == 3 for values in ids.values())
        and absence.get('run_ids') == ids['run_id'], 'screen logical identities/absence differ')
    require(report.get('schema') == 'rsi-memory-v1.solver-calibration-report/v1'
        and report.get('campaign') == CAMPAIGN and report.get('protocol_sha256') == preflight['protocol']['sha256']
        and type(report.get('stages')) is list and len(report['stages']) == 1,
        'must compose the actual current strict screen-only calibration report')
    screen = report['stages'][0]
    require(screen.get('kind') == 'screen' and screen.get('profile_id') == 'claude-sonnet5-low'
        and screen.get('stage') == 'stage2-claude-low-clean-current-screen-002'
        and screen.get('terminal_status') == 'finished' and screen.get('accepted') is True
        and screen.get('evidence_issues') == [] and len(screen.get('cells',[])) == 3,
        'strict screen stage was not accepted')
    require(independent.get('cohort_id') == COHORT
        and independent.get('screen_config_sha256') == expected_screen['sha256']
        and independent.get('source_pins_sha256') == preflight['source_pins']['sha256']
        and independent.get('actual_started') == independent.get('valid_quality_results') == 3,
        'independent audit does not bind current3 screen source/config')
    for observed, receipt in zip(screen['cells'],records):
        wire = observed.get('actual_wire',{})
        require(observed.get('cell_id') == receipt['cell_id'] and observed.get('run_id') == receipt['run_id']
            and observed.get('session_id') == receipt['agent_session_id']
            and all(observed.get(k) is True for k in ('safe_completion_verified','target_pass','regression_pass','cleanup_proven','no_memory_verified'))
            and observed.get('evidence_issues') == [] and wire.get('status') == 'observed'
            and wire.get('requested_model_id') == wire.get('resolved_model_id') == 'claude-sonnet-5'
            and wire.get('parameters') == MODEL_PARAMETERS and wire.get('inference_parameter_capture_complete') is True
            and type(wire.get('model_request_count')) is int and 0 < wire['model_request_count'] == wire.get('inference_request_count') <= 100,
            'strict screen row or actual LOW3 wire differs from root-issued receipt')


def verify_preflight(config_path, config_sha, preflight_path, preflight_sha,
                     source_path, source_sha, *, output_must_be_new=True, reservation_exists=False):
    preflight = read_pinned(preflight_path, preflight_sha)
    require(preflight.get('schema') == PREFLIGHT_SCHEMA and preflight.get('status') == 'PASS'
        and preflight.get('cohort_id') == COHORT and preflight.get('development_only') is True
        and preflight.get('held_out_admitted') is False and preflight.get('native_gate_policy') == 'existing_unmodified_gates_required_no_bypass'
        and preflight.get('historical_results_pooled') is False, 'wrong/missing current-cohort preflight')
    require(preflight.get('execution_limits') == LIMITS
        and preflight.get('expected_wire') == {'model':'claude-sonnet-5','parameters':MODEL_PARAMETERS}
        and preflight.get('expected_image_content_id') == IMAGE,
        'exact LOW3/9001004/image preflight scope required; no native acceptance inferred')
    source = preflight['source_pins']
    require(source['path'] == source_path and source['sha256'] == source_sha, 'source args differ')
    pins = read_pinned(source_path, source_sha)
    require(type(pins) is dict and pins and canonical(pins) == source['canonical_sha256']
        and all(type(p) is str and type(h) is str and re.fullmatch('[0-9a-f]{64}',h) and sha(inside(p)) == h for p,h in pins.items()),
        'source bytes/inventory changed')
    require(implementation_manifest() == preflight['implementation_manifest'], 'selected implementation changed')
    full_python = {p.relative_to(ROOT).as_posix() for base in ('src/agent_memory_lab','tools/rsi_memory_study')
                   for p in (ROOT/base).rglob('*.py')}
    require(full_python and full_python.issubset(pins), 'complete src/rsi Python source inventory missing')
    r3_pins = pinned_item(preflight['r3_source_pins'])
    r3_absence = pinned_item(preflight['r3_absence'])
    r3_audit = pinned_item(preflight['r3_independent_main_audit'])
    require(preflight['r3_source_pins']['sha256'] == '26e3c94d37f506051a02c1e02e5598e9ecf2471bdf94e87740d299d840780552'
        and canonical(r3_pins) == '50b41189049f4493fc686a25daf2c1c2177979a38addf50a23d90fa40225d4cf'
        and preflight['r3_independent_main_audit']['sha256'] == 'f064bd4e25335b61914cbc05f3a79f6f1e516020b0b17e61d18788e1cd52b2ec'
        and len(r3_pins) == 199 and set(r3_pins).issubset(pins)
        and r3_absence.get('status') == 'PASS' and r3_absence.get('all_owned_absent') is True
        and r3_absence.get('source_pins_unchanged') is True and r3_absence.get('implementation_manifest_unchanged') is True
        and r3_absence.get('source_pins_canonical_sha256') == canonical(r3_pins)
        and r3_audit.get('status') == 'PASS' and r3_audit.get('issues') == [], 'R3 whole-close source floor missing')
    helper_pins = preflight['helper_pins']
    require(type(helper_pins) is dict and set(helper_pins) == set(HELPERS)
        and all(pins.get(p) == h == sha(inside(p)) for p,h in helper_pins.items()), 'six existing default helpers required')
    for key in ('launcher','close_reader','support','observer'):
        item = preflight[key]
        require(set(item) == {'path','sha256'} and pins.get(item['path']) == item['sha256'] == sha(inside(item['path'])),
            'new tool/owned helper bytes not bound')
    require(preflight['support'] == {'path': str(Path(__file__).resolve().relative_to(ROOT)), 'sha256': sha(Path(__file__))}, 'support identity changed')
    required_json = dict(preflight['required_json_pins'])
    require(required_json.get(IMAGE_LOCK['path']) == IMAGE_LOCK['sha256']
        and 'src/agent_memory_lab/cli/core_v1_batch_1.runtime-lock.json' in required_json
        and all(p.endswith('.json') and pins.get(p) == h == sha(inside(p)) for p,h in required_json.items()),
        'necessary JSON/derived image lock not pinned')
    protocol = pinned_item(preflight['protocol'])
    benchmark = protocol.get('benchmark',{})
    require(benchmark.get('scenario_id') == 'swe-context-sympy-10' and benchmark.get('task_id') == 'rel-19484'
        and benchmark.get('projection_sha256') == '9a3c3db98e65729cb32d5af48d5ccf01d22fcedae38b77548bc9529fa4dd0c8b'
        and benchmark.get('catalog_sha256') == 'f8ed19e87173e5a7ff3ac655c1eb26284bcd03870bec8ec0856be55076094853'
        and benchmark.get('source_revision') == 'memory-probe-v1:sha256:6f408b92eb06af04db377a46b6a4d10a88928fd2744fc3916081bdec64ef6a9e'
        and benchmark.get('fixed_evaluation_semantic_commitment') == SEMANTICS,
        'fixed original benchmark semantics required')
    require(pins.get(preflight['protocol']['path']) == preflight['protocol']['sha256']
        and protocol.get('cohort_id') == COHORT and protocol.get('historical_results_pooled') is False
        and protocol.get('no_retries_or_replacements') is True, 'new frozen protocol identity missing')
    stage_configs = preflight['stage_configs']
    require(type(stage_configs) is dict and set(stage_configs) == {'screen','confirm'}, 'finite3+5 configs required')
    configs = {}
    for lane,item in stage_configs.items():
        cfg = pinned_item(item)
        require(pins.get(item['path']) == item['sha256']
            and preflight['config_pins'].get(item['path']) == item['sha256']
            and verify_config(cfg,preflight['protocol']['sha256']) == lane, 'frozen stage differs')
        configs[lane] = cfg
    require(preflight['config_pins'].get(config_path) == config_sha, 'selected config not predeclared')
    config = read_pinned(config_path, config_sha)
    lane = verify_config(config,preflight['protocol']['sha256'])
    require(stage_configs[lane] == {'path':config_path,'sha256':config_sha}, 'selected phase mismatch')
    output = inside(config['output'],existing=False)
    if output_must_be_new:
        require(not output.exists(), 'output already exists; no retries')
    record_root = inside(CAMPAIGN+'/launch-records',existing=False)
    if record_root.exists():
        require(record_root.is_dir() and not record_root.is_symlink()
            and {p.name for p in record_root.iterdir()}.issubset({'screen-001','confirm-001'}), 'unknown cohort launch records')
    record = record_root/(lane+'-001')
    if not reservation_exists:
        require(not record.exists(), 'launch reservation already exists; no retry')
    if lane == 'screen':
        require(not (record_root/'confirm-001').exists() and not inside(CAMPAIGN+'/confirm-001',existing=False).exists(), 'confirm already reserved')
    else:
        verify_screen_gate(preflight,pins,stage_configs['screen'])
    return preflight,config,output,lane
