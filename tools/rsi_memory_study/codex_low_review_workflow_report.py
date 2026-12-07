"""Finite archived proof for the Codex LOW implementation/fresh-review workflow.

Only public-input bytes and bounded metadata are read. Archived Python is parsed
as data, never imported or executed. Two CLI interactions are distinct from
independent reasoning, semantic check execution, or provider prompt visibility.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
from pathlib import Path
import re

SCHEMA = "rsi-memory-v1.codex-low-review-workflow-proof/v1"
WORKFLOW_ID = "codex-low-implement-review-v1"
IMAGE = "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
PROFILE_ID = "codex-sol61-low-cli01591"
CLIENT_ID = "codex01591-low-none-v1"
PARAMETERS = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "low", "verbosity": "low"}
MODULE = "experiment_orchestrator/memory_probe_codex_low_review_workflow.py"
BINDING = "experiment_orchestrator/memory_probe_codex01591_low.py"
GATEWAY = "implementations/agents/codex/learning_declared_gateway.py"
POLICY = "experiment_orchestrator/memory_probe_agent_policy.py"
HELPERS = ("run_stage.py", "profiles.py", "diagnostics.py", "source_evidence.py",
    "source_trace.py", "mechanisms.py", "codex01591_image.py", "report.py", "codex_low_review_workflow_report.py")
MODULES = (MODULE, BINDING, POLICY, GATEWAY, "implementations/execution/docker.py", "implementations/execution/production_docker.py")
_SEMANTIC = {"evaluator_id", "evaluator_runtime_sha256", "evaluator_configuration_sha256",
    "invocation_plan_sha256", "authoritative_guard_assets_sha256", "evaluation_request_context_sha256"}
_UUID4 = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z')
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_ORIGINAL = {
    'projection_sha256': '9a3c3db98e65729cb32d5af48d5ccf01d22fcedae38b77548bc9529fa4dd0c8b',
    'catalog_sha256': 'f8ed19e87173e5a7ff3ac655c1eb26284bcd03870bec8ec0856be55076094853',
    'source_revision': 'memory-probe-v1:sha256:6f408b92eb06af04db377a46b6a4d10a88928fd2744fc3916081bdec64ef6a9e',
}
_ORIGINAL_FIXED = {
    'evaluator_id': 'swebench',
    'evaluator_runtime_sha256': '6fcaa60b8e0bf8516f65723a6455b99cb5343ac351699a2f411b8e6370ed0d6c',
    'evaluator_configuration_sha256': '168f5a0411cf8ce663b543015f4fceac98c54cbb81978d6da2552285a3a67a70',
    'invocation_plan_sha256': '2dce0b905c7621b799e8e4dc2a9a934faaedbd2112e81fad13c5b040c02ac4ab',
    'authoritative_guard_assets_sha256': 'e198084ffc9f0739189215329d730598807b55f00d297e0eb741ca7a2f6ffc78',
}
_NATIVE_FIELDS = {
    'schema', 'status', 'scope', 'native_thread_sha256', 'first_exec', 'resume',
    'input_sha256', 'input_bytes', 'stream_sha256', 'stream_bytes', 'completion_events',
    'assistant_message_count', 'result_input_tokens', 'result_cached_input_tokens', 'result_output_tokens',
}
_ARGUMENT_FIELDS = {'schema','scope','layer','input_sha256','input_bytes','argv_sha256','first_exec','resume'}
_LOCK_FIELDS = {'schema','image_content_id','image_reference','platform','parent_solver_image_content_id',
    'parent_solver_lock_sha256','public_package_metadata','artifact_file_manifest_sha256',
    'build_context_sha256','image_admission_manifest_sha256'}
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\Z")


def _obj(v): return v if type(v) is dict else {}
def _objects(v): return v if type(v) is list and all(type(x) is dict for x in v) else []
def _sha(v): return hashlib.sha256(v if type(v) is bytes else v.encode()).hexdigest()
def _bytes(v): return json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
def _canonical(v): return _sha(_bytes(v))
def _hash(v): return type(v) is str and _HEX.fullmatch(v) is not None
def _uuid(v): return type(v) is str and _UUID4.fullmatch(v) is not None
def _text(v): return type(v) is str and bool(v.strip())
def _int(v, low=0, high=None): return type(v) is int and v >= low and (high is None or v <= high)
def _number(v): return type(v) in (int, float) and math.isfinite(v)
def _require(issues, code, condition):
    if not condition and code not in issues: issues.append(code)


def _unique(pairs):
    value={}
    for key,item in pairs:
        if key in value:raise ValueError('duplicate evidence field')
        value[key]=item
    return value


def _nonfinite(_value):raise ValueError('nonfinite evidence number')


def _read(path, directory, issues, code, *, json_value=True, limit=1048576):
    try:
        relative = path.relative_to(directory)
        if any((directory / Path(*relative.parts[:i])).is_symlink() for i in range(1, len(relative.parts)+1)):
            raise ValueError("symlink")
        if not path.resolve().is_relative_to(directory.resolve()) or not path.is_file() or path.stat().st_size > limit:
            raise ValueError("bounded ordinary file required")
        before = path.stat(); raw = path.read_bytes(); after = path.stat()
        if (before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns):
            raise ValueError("metadata changed")
        return (json.loads(raw,object_pairs_hook=_unique,parse_constant=_nonfinite), raw) if json_value else (raw, raw)
    except (OSError, ValueError, TypeError, UnicodeError):
        _require(issues, code, False); return None, None


class _Syntax:
    """Finite constant/definition expressions only; no archived code execution."""
    def __init__(self, raw, env=None):
        self.tree = ast.parse(raw); self.env = dict(env or {}); self.resolving = set()
    def value(self, n):
        if isinstance(n, ast.Constant): return n.value
        if isinstance(n, ast.Name): return self.env[n.id] if n.id in self.env else self.constant(n.id)
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add): return self.value(n.left)+self.value(n.right)
        if isinstance(n, ast.JoinedStr): return ''.join(str(self.value(v.value)) if isinstance(v,ast.FormattedValue) and v.conversion==-1 and v.format_spec is None else self.value(v) for v in n.values)
        if isinstance(n, (ast.Tuple, ast.List, ast.Set)):
            v=[self.value(x) for x in n.elts];return tuple(v) if isinstance(n,ast.Tuple) else set(v) if isinstance(n,ast.Set) else v
        if isinstance(n,ast.Dict):
            out={}
            for k,v in zip(n.keys,n.values):
                if k is None: out.update(self.value(v))
                else: out[self.value(k)]=self.value(v)
            return out
        if isinstance(n,ast.Call):
            args=[self.value(x) for x in n.args];kwargs={k.arg:self.value(k.value) for k in n.keywords}
            if isinstance(n.func,ast.Name):
                if n.func.id=='len':return len(*args)
                if n.func.id=='dict':return dict(*args,**kwargs)
                if n.func.id=='tuple':return tuple(*args)
                if n.func.id=='_sha':return _sha(*args)
                if n.func.id=='_canonical':return _canonical(*args)
            if isinstance(n.func,ast.Attribute):
                if n.func.attr=='encode':return self.value(n.func.value).encode(*args,**kwargs)
                if n.func.attr=='hexdigest':return self.value(n.func.value)
                if isinstance(n.func.value,ast.Name) and n.func.value.id=='hashlib' and n.func.attr=='sha256':return _sha(*args)
                if isinstance(n.func.value,ast.Name) and n.func.value.id=='json' and n.func.attr=='dumps':return json.dumps(*args,**kwargs)
        raise ValueError("unsupported archived definition expression")
    def constant(self, name):
        for node in self.tree.body:
            if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id==name for t in node.targets):
                if name in self.resolving: raise ValueError('cyclic archived constant')
                self.resolving.add(name)
                try: self.env[name]=self.value(node.value)
                finally: self.resolving.remove(name)
                return self.env[name]
        raise ValueError("missing archived definition")
    def returns(self,name):
        fn=next(n for n in self.tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
        return self.value(next(n.value for n in fn.body if isinstance(n,ast.Return)))


def _archive(directory, stage, seal, issues):
    impl,_=_read(directory/stage/'implementation.json',directory,issues,'implementation_archive_missing')
    impl=_obj(impl);files=_obj(impl.get('files'));helpers=_obj(seal.get('execution_helpers'));raws={}
    _require(issues,'implementation_archive_invalid',impl.get('schema_version')=='memory-probe-local-implementation-v1' and impl.get('source_archive')=='implementation-source')
    for name in HELPERS:
        raw,_=_read(directory/name,directory,issues,'helper_archive_missing',json_value=False)
        _require(issues,'helper_archive_hash_invalid',raw is not None and _hash(helpers.get(name)) and _sha(raw)==helpers.get(name))
    for name in MODULES:
        raw,_=_read(directory/stage/'implementation-source'/name,directory,issues,'module_archive_missing',json_value=False)
        _require(issues,'module_archive_hash_invalid',raw is not None and _hash(files.get(name)) and _sha(raw)==files.get(name))
        if raw is not None:raws[name]=raw
    return raws


def _frozen(raws):
    p=_Syntax(raws[POLICY])
    for name in ('CONTRACT_CONTRASTS_POLICY_ID','CONTRACT_CONTRASTS_POLICY_TEXT','CONTRACT_CONTRASTS_POLICY_SHA256',
        'CONTRACT_CONTRASTS_POLICY_SELECTION','CONTRACT_CONTRASTS_POLICY_SUFFIX','_CLAUDE_LOW_PY39_GUIDANCE'):
        p.constant(name)
    binding=_Syntax(raws[BINDING]);binding.constant('CLIENT_ID');binding.constant('SDK_PREFIX')
    n=_Syntax(raws[MODULE],{**p.env,**binding.env})
    # The producer's final finite exported constants are read below after the
    # matching definition; no class, import, or arbitrary function executes.
    for name in ('WORKFLOW_ID','RECEIPT_SCHEMA','BASE_SUFFIX','IMPLEMENTATION_SUFFIX','REVIEW_SUFFIX','MAX_WORKFLOW_RECEIPT_BYTES','MAX_NATIVE_INPUT_BYTES'):
        n.constant(name)
    definition=n.constant('_DEFINITION')
    if n.env['WORKFLOW_ID']!=WORKFLOW_ID:raise ValueError('wrong archived workflow')
    selection={'workflow_id':WORKFLOW_ID,'sha256':_canonical(definition)}
    gateway=_Syntax(raws[GATEWAY]);common=gateway.constant('_COMMON_ARGUMENT_TEMPLATE')
    if type(common) is not tuple or not all(type(x) is str for x in common):raise ValueError('invalid archived gateway template')
    n.env['SDK_PREFIX']=binding.env['SDK_PREFIX'];n.env['GATEWAY_COMMON']=tuple(v.replace('{model_gateway_alias}','model') for v in common)
    return n.env,selection,{**definition,'sha256':selection['sha256']}


def _native_proof(v):
    """A successful CLI root turn is interaction evidence, not semantic proof."""
    if type(v) is not dict or set(v)!=_NATIVE_FIELDS:return False
    events=v.get('completion_events')
    return (v.get('schema')=='rsi-memory-v1.codex-low-review-native/v1' and v.get('status')=='observed'
        and v.get('scope')=='native_cli_thread_usage_not_provider_prompt_or_semantic_checks'
        and all(_hash(v.get(k)) for k in ('native_thread_sha256','input_sha256','stream_sha256'))
        and v.get('first_exec') is True and v.get('resume') is False
        and _int(v.get('input_bytes'),1,120000) and _int(v.get('stream_bytes'),1,16*1024*1024)
        and type(events) is dict and set(events)=={'thread.started','turn.completed','turn.failed','error'}
        and all(_int(events.get(k),count,count) for k,count in (('thread.started',1),('turn.completed',1),('turn.failed',0),('error',0)))
        and _int(v.get('assistant_message_count'),1,20000)
        and all(_int(v.get(k),0,10**12) for k in ('result_input_tokens','result_cached_input_tokens'))
        and _int(v.get('result_output_tokens'),1,10**12))


def _arguments(e, full, layer):
    prefix=e['SDK_PREFIX']
    if type(prefix) is not tuple or not prefix or prefix[0]!='/usr/local/bin/codex':raise ValueError('invalid archived SDK prefix')
    if layer=='sdk':return (*prefix,'--',full)
    if layer!='effective':raise ValueError('invalid native argument layer')
    args=[prefix[0],*e['GATEWAY_COMMON'],'--config','model_reasoning_effort="low"',*prefix[1:],'--',full]
    slot=args.index('--model');args[slot+1]='gpt-6.1-sol'
    return (args[0],'--config','web_search="disabled"','--config','model_supports_reasoning_summaries=true',
        '--config','model_reasoning_summary="none"',*args[1:])


def _argument_proof(v,e,full,layer):
    return (type(v) is dict and set(v)==_ARGUMENT_FIELDS
        and v.get('schema')=='rsi-memory-v1.codex-low-review-native-argument/v1'
        and v.get('scope')=='native_argument_hash_not_provider_wire_prompt' and v.get('layer')==layer
        and v.get('input_sha256')==_sha(full) and _int(v.get('input_bytes'),len(full.encode()),len(full.encode()))
        and v.get('argv_sha256')==_canonical(list(_arguments(e,full,layer)))
        and v.get('first_exec') is True and v.get('resume') is False)


def _client_binding(request,plan,t,directory,repo,issues):
    binding,raw=_read(directory/'native-client.json',directory,issues,'native_client_binding_missing')
    expected={'client_id':CLIENT_ID,'profile_id':PROFILE_ID,'cli_version':'codex-cli 0.159.1','image_content_id':IMAGE,
        'platform':'linux/arm64','hook_support':'unsupported_unqualified','capture_support':'unsupported_unqualified',
        'memory_support':'unsupported_unqualified','native_model_slot':'existing_validated_gpt5.6_to_exact_sol61_low_before_spawn'}
    _require(issues,'native_client_binding_invalid',binding==t.get('native_client')==expected and raw is not None
        and _obj(plan.get('notes')).get('native_client_sha256')==_sha(raw))
    ref=_obj(request.get('native_client_solver_lock'));path=ref.get('path')
    if set(ref)!={'path','sha256'} or type(path) is not str or Path(path).is_absolute() or '..' in Path(path).parts:
        _require(issues,'native_solver_lock_invalid',False);return
    lock,lraw=_read(repo/path,repo,issues,'native_solver_lock_missing',limit=65536)
    lock=_obj(lock)
    helper_raw,_=_read(directory/'codex01591_image.py',directory,issues,'native_image_helper_missing',json_value=False)
    image=_Syntax(helper_raw)
    _require(issues,'native_solver_lock_invalid',lraw is not None and _hash(ref.get('sha256')) and _sha(lraw)==ref['sha256']
        and set(lock)==_LOCK_FIELDS and lock.get('schema')==image.constant('SCHEMA')
        and lock.get('image_content_id')==IMAGE and lock.get('image_reference')=='agent-memory-lab-codex01591-probe-solver@'+IMAGE
        and lock.get('platform')=='linux/arm64' and lock.get('parent_solver_image_content_id')==image.constant('PARENT_ID')
        and lock.get('parent_solver_lock_sha256')==image.constant('PARENT_LOCK_SHA256')
        and lock.get('public_package_metadata')==image.constant('METADATA')
        and all(_hash(lock.get(k)) for k in ('artifact_file_manifest_sha256','build_context_sha256','image_admission_manifest_sha256')))


def verify_codex_low_review_workflow_chain(*,assignment,actual,telemetry,directory,root,seal,variant,request=None,plan=None,verified_budget=None):
    issues=[];result={'schema':SCHEMA,'workflow_id':WORKFLOW_ID,'status':'unproven','evidence_issues':issues,
        'actual_model_id':None,'actual_parameters':None,'mechanism_complete':None,'semantic_check_execution':'unknown','independent_reasoning':'not_established',
        'provider_prompt_observation':'not_observed','model_application':'unknown','messages_v3_inherited':False,
        'per_role_gateway_request_counts':None,'per_role_gateway_request_counts_scope':'not_observed',
        'driver_source_scope':'external_full_source_inventory_not_stage_archive','target_pass':_obj(actual).get('target_pass'),'regression_pass':_obj(actual).get('regression_pass')}
    try:
        assignment,actual,t,seal,variant,request,plan,budget=map(_obj,(assignment,actual,telemetry,seal,variant,request,plan,verified_budget))
        directory,root=Path(directory),Path(root)
        stage,cid=request.get('stage'),assignment.get('cell_id')
        if not directory.resolve().is_relative_to(root.resolve()) or not all(type(v) is str and _COMPONENT.fullmatch(v) for v in(stage,cid,assignment.get('scenario_id'),assignment.get('task_id'))):raise ValueError('unsafe finite stage')
        raws=_archive(directory,stage,seal,issues);e,selection,configured=_frozen(raws)
        _require(issues,'workflow_configuration_invalid',request.get('agent_workflow')==selection and request.get('profile_id')==PROFILE_ID and request.get('native_client')==CLIENT_ID and request.get('source_trace',False) is False
            and not any(k in request for k in ('agent_policy','none_prompt_rendering','capture_format','workflow_context','task_environment','source_package','capture_strategy','delivery_timing','goal' )))
        _require(issues,'none_memory_capture_invalid',assignment.get('arm')=='none' and assignment.get('role') in ('calibration','target')
            and not any(k in assignment for k in ('memory','memory_control')) and variant.get('status')=='verified' and variant.get('mechanism_id')=='none'
            and variant.get('body_sha256') is None and t.get('source') is t.get('success_capture') is False and plan.get('success_capture') is False)
        model=_obj(_obj(budget.get('attempt_policy')).get('model'));pb=_obj(plan.get('budget'))
        _require(issues,'single_fixed_parent_budget_invalid',all(_int(v,x,x) for v,x in((request.get('source_seconds'),900),(request.get('reader_seconds'),900),(request.get('idle_seconds'),800),(request.get('evaluation_seconds'),120),(request.get('source_attempts'),2),
            (budget.get('source_seconds'),900),(budget.get('reader_seconds'),900),(budget.get('diagnostic_no_progress_seconds'),800),(budget.get('evaluation_seconds'),120),(budget.get('source_max_attempts'),2),(budget.get('target_max_attempts'),1),
            (model.get('max_provider_requests_per_attempt'),100),(model.get('max_concurrent_provider_requests'),4))) and pb.get('agent_id')=='codex' and pb.get('reader_effort')=='low' and all(_int(pb.get(k),v,v) for k,v in (('reader_timeout_seconds',900),('source_timeout_seconds',900),('evaluation_timeout_seconds',120),('source_max_attempts',2))))
        _require(issues,'sealed_request_plan_identity_invalid',seal.get('request_sha256')==_canonical(request)==_obj(plan.get('notes')).get('request_sha256') and plan.get('image')==IMAGE and _hash(plan.get('base_gateway_profile_sha256')))
        descriptor,descriptor_raw=_read(directory/'agent-workflow.json',directory,issues,'workflow_descriptor_missing')
        _require(issues,'workflow_descriptor_plan_join_invalid',descriptor=={'configured':configured,'application_status':'configured_only_not_application_proof'} and descriptor_raw is not None and _obj(plan.get('notes')).get('agent_workflow')==configured and _obj(plan.get('notes')).get('agent_workflow_descriptor_sha256')==_sha(descriptor_raw))
        limit=e['MAX_WORKFLOW_RECEIPT_BYTES'];_require(issues,'workflow_receipt_limit_invalid',_int(limit,65536,65536) and _int(configured.get('max_receipt_bytes'),65536,65536) and _int(configured.get('max_native_input_bytes'),120000,120000))
        path=directory/stage/'workflow-receipts'/(cid+'.json');r,rraw=_read(path,directory,issues,'workflow_receipt_missing',limit=limit);r=_obj(r);meta=_obj(t.get('agent_workflow'))
        _require(issues,'workflow_receipt_raw_join_invalid',rraw is not None and meta.get('configured')==configured and meta.get('receipt_path')==str(path) and meta.get('receipt_sha256')==_sha(rraw) and meta.get('observed_receipt')==r and r.get('schema')==e['RECEIPT_SCHEMA'] and r.get('workflow')==configured and r.get('run_id')==actual.get('run_id') and r.get('coding_task_id')==assignment.get('task_id') and r.get('scenario_id')=='memory-probe-v1-'+assignment['scenario_id']+'-'+assignment['task_id'] and _int(r.get('task_position'),1,1) and _uuid(r.get('outer_session_id')) and r.get('outer_session_id')==t.get('session_id'))
        _require(issues,'two_stage_completion_unproven',meta.get('application_status')=='completed' and r.get('completed') is r.get('local_finalization_returned') is True and _int(r.get('formal_phase_call_count'),1,1) and r.get('formal_feedback_forwarded') is False and r.get('proposer_output_forwarded') is False and r.get('review_input_precommitted') is True and r.get('per_role_gateway_request_counts') is None and r.get('semantic_check_execution')=='unknown' and not any(r.get(k) is True for k in ('failed','finalization_failed','receipt_recording_failed')))
        phases=_objects(t.get('phases'));phase=phases[0] if phases else {};wire=_obj(phase.get('gateway_runtime'));shared=_obj(phase.get('workflow_shared_phase'))
        wire_valid=wire.get('status')=='observed' and wire.get('requested_model_id')==wire.get('resolved_model_id')=='gpt-6.1-sol' and _canonical(wire.get('parameters'))==_canonical(PARAMETERS) and wire.get('inference_parameter_capture_complete') is True and _int(wire.get('inference_request_count'),2,100) and wire.get('inference_request_count')==wire.get('model_request_count') and _hash(wire.get('content_sha256'))
        _require(issues,'actual_LOW4_complete_wire_unproven',wire_valid)
        start,end,deadline=(shared.get(k) for k in('agent_started_monotonic','agent_ended_monotonic','agent_deadline_monotonic'))
        _require(issues,'shared_one_parent900_grant_unproven',shared.get('schema')=='rsi-memory-v1.workflow-shared-phase-evidence/v1' and shared.get('status')=='observed' and shared.get('provider')=='codex' and shared.get('workflow_id')==WORKFLOW_ID and shared.get('attempt_id')==r.get('attempt_id') and shared.get('grant_id')==str(r.get('attempt_id'))+':grant' and shared.get('outer_session_id')==r.get('outer_session_id') and shared.get('coding_task_id')==assignment.get('task_id') and _int(shared.get('resolved_agent_phase_timeout_seconds'),900,900) and all(_number(x) for x in(start,end,deadline)) and start<=end<=deadline and abs(deadline-start-900)<1e-6 and shared.get('grant_state_transitions')==['active','revoking','revoked'] and _int(shared.get('max_provider_requests_per_attempt'),100,100) and _int(shared.get('max_concurrent_provider_requests'),4,4) and _int(shared.get('model_request_count'),2,100) and shared.get('per_role_gateway_request_counts') is None and shared.get('raw_provider_output_persisted') is False and shared.get('model_request_count')==wire.get('model_request_count') and shared.get('model_runtime_observation_content_sha256')==wire.get('content_sha256'))
        _require(issues,'shared_parent_native_close_unproven',all(shared.get(k) is True for k in('grant_revoked','streams_drained','environment_quiescent','usage_observed','transcript_segment_sealed','usage_segment_sealed','gateway_policy_compliant','model_usage_segment_sealed','oauth_usage_segment_sealed','agent_process_streams_drained','model_gateway_streams_drained','oauth_gateway_streams_drained')) and all(_int(shared.get(k),0,0) for k in('active_request_count_at_seal','gateway_active_request_count_at_seal','process_active_count_at_seal','model_active_request_count_at_seal','oauth_active_request_count_at_seal')))
        rows=_objects(shared.get('transcripts'));stages=_objects(r.get('stages'));diagnostics,_=_read(directory/stage/'diagnostics'/(cid+'.json'),directory,issues,'independent_native_diagnostics_missing');diagnostics=_obj(diagnostics);processes=_objects(diagnostics.get('processes'))
        _require(issues,'actual_two_native_processes_unproven',len(rows)==len(stages)==len(processes)==2 and diagnostics.get('recording_failed') is False)
        repo=root.parents[1];_client_binding(request,plan,t,directory,repo,issues);public_path=repo/'benchmarks/coding_agent_memory_continuity/repository_scenarios'/assignment['scenario_id']/'public/coding_tasks'/(assignment['task_id']+'.md')
        public,_=_read(public_path,repo,issues,'sealed_public_input_unavailable',json_value=False,limit=120000)
        if public is None:raise ValueError('public bytes unavailable')
        base=public+e['BASE_SUFFIX'].encode();_require(issues,'common_baseline_input_recomputed',r.get('original_input_sha256')==_sha(public) and r.get('original_input_bytes')==len(public) and r.get('baseline_input_sha256')==_sha(base) and r.get('baseline_input_bytes')==len(base))
        children=[];sessions=[];observations=[]
        for index,(record,tr,process) in enumerate(zip(stages,rows,processes)):
            role=('implementation','review')[index];suffix=e['IMPLEMENTATION_SUFFIX'] if index==0 else e['REVIEW_SUFFIX'];full=base+suffix.encode();pair=_obj(record.get('input_pairing'));native=_obj(record.get('native_process'));obs=_obj(native.get('codex_low_review_native'));actual_obs=_obj(process.get('codex_low_review_native'));children.append(pair.get('child_session_id') if _uuid(pair.get('child_session_id')) else None);sessions.append(obs.get('native_thread_sha256') if _hash(obs.get('native_thread_sha256')) else None);observations.append(obs if _native_proof(obs) else None)
            _require(issues,'role_complete_native_input_pairing_invalid',record.get('role')==pair.get('role')==role and record.get('typed_completed') is True and _uuid(pair.get('child_session_id')) and pair.get('child_session_id')!=r.get('outer_session_id') and pair.get('attempt_id')==r.get('attempt_id') and pair.get('baseline_input_sha256')==_sha(base) and pair.get('baseline_input_bytes')==len(base) and pair.get('suffix_sha256')==_sha(suffix) and pair.get('suffix_bytes')==len(suffix.encode()) and pair.get('session_start_input_sha256')==pair.get('initial_phase_input_sha256')==native.get('input_sha256')==tr.get('input_sha256')==_sha(full) and pair.get('session_start_input_bytes')==pair.get('initial_phase_input_bytes')==native.get('input_bytes')==tr.get('input_bytes')==len(full) and _int(len(full),1,120000) and _int(pair.get('append_count'),1,1) and _int(pair.get('phase_call_count'),1,1) and all(pair.get(k) is True for k in('prefix_preserved','initial_phase_request_observed','paired_input_hashes_match','delegate_result_returned','local_finalization_returned')) and pair.get('delegate_failed') is not True)
            _require(issues,'per_role_real_CLI_inference_unproven',_native_proof(obs) and obs==actual_obs==tr.get('codex_low_review_native') and obs.get('input_sha256')==_sha(full) and obs.get('input_bytes')==len(full) and obs.get('stream_sha256')==tr.get('stdout_sha256') and obs.get('stream_bytes')==tr.get('stdout_bytes')==process.get('stdout_bytes') and process.get('status')=='returned' and _int(process.get('exit_code'),0,0) and _argument_proof(native.get('native_argument'),e,full.decode(),'sdk') and native.get('native_argument')==process.get('codex_low_review_native_argument') and _argument_proof(tr.get('native_argument'),e,full.decode(),'effective') and _int(native.get('process_ordinal'),index+1,index+1) and native.get('transport_returned') is True and _int(native.get('exit_code'),0,0) and not any(native.get(k) is True for k in('transport_failed','untyped_result','native_observation_failed')))
            _require(issues,'actual_order_parent_remaining_unproven',_int(tr.get('sequence_number'),index+1,index+1) and _int(tr.get('exit_code'),0,0) and tr.get('lifecycle_proven') is True and all(_number(x) for x in(start,end,tr.get('started_monotonic'),tr.get('ended_monotonic'),tr.get('remaining_parent_seconds_at_start'))) and start<=tr['started_monotonic']<=tr['ended_monotonic']<=end and abs(tr['remaining_parent_seconds_at_start']-(deadline-tr['started_monotonic']))<1e-6 and tr['remaining_parent_seconds_at_start']>0 and (index==0 or rows[index-1]['ended_monotonic']<=tr['started_monotonic']))
        _require(issues,'two_fresh_native_and_logical_sessions_unproven',len(children)==len(sessions)==2 and len(set(children))==len(set(sessions))==2)
        attempts=_objects(t.get('attempts'));a=attempts[0] if len(attempts)==1 else {};semantic=_obj(a.get('evaluation_semantic_commitment'));pv=_obj(t.get('provenance'));commitment=_obj(_obj(plan.get('task_commitments')).get(assignment['scenario_id']+'/'+assignment['task_id']))
        _require(issues,'one_final_evaluation_snapshot_semantics_unproven',len(attempts)==1 and a.get('requested_effort')=='low' and a.get('attempt_id')==r.get('attempt_id') and a.get('agent_session_id')==r.get('outer_session_id') and _text(a.get('evaluation_id')) and a.get('evaluation_reused') is False and a.get('infrastructure_failure') is False and _hash(a.get('candidate_snapshot_sha256')) and a.get('candidate_snapshot_sha256')==a.get('evaluated_snapshot_sha256') and set(semantic)==_SEMANTIC and all(_hash(semantic.get(k)) for k in _SEMANTIC-{'evaluator_id'}) and _text(semantic.get('evaluator_id')) and pv.get('agent_image')==IMAGE and pv.get('coding_task_id')==assignment['task_id'] and semantic==pv.get('evaluation_semantic_commitment') and commitment=={'projection_sha256':pv.get('scenario_content_sha256'),'catalog_sha256':pv.get('catalog_sha256')} and all(_hash(commitment.get(k)) for k in('projection_sha256','catalog_sha256')) and a.get('target_passed') is actual.get('target_pass') and a.get('regression_passed') is actual.get('regression_pass') and type(actual.get('target_pass')) is type(actual.get('regression_pass')) is bool)
        original=(assignment.get('scenario_id'),assignment.get('task_id'))==('swe-context-sympy-10','rel-19484')
        calibration=(assignment.get('scenario_id'),assignment.get('task_id'))==('memory-probe-synthetic-v2','numeric-related-v1')
        _require(issues,'finite_public_task_scope_invalid',(original and assignment.get('role')=='target') or (calibration and assignment.get('role')=='calibration'))
        if original:
            _require(issues,'original_benchmark_commitments_changed',commitment=={k:_ORIGINAL[k] for k in ('projection_sha256','catalog_sha256')} and pv.get('source_revision')==_ORIGINAL['source_revision'] and all(semantic.get(k)==v for k,v in _ORIGINAL_FIXED.items()))
        _require(issues,'phase_elapsed_bounds_unproven',all(_number(p.get('elapsed_seconds')) and 0<=p['elapsed_seconds']<=bound for p,bound in zip(phases,(900,120,120))))
        _require(issues,'typed_final_evaluation_and_cleanup_unproven',[(p.get('stage'),p.get('result')) for p in phases]==[('diagnostic','CandidateCompleted'),('evaluation','LearningOperationCompleted'),('close','LearningOperationCompleted')] and actual.get('status')=='completed' and actual.get('cleanup_proven') is t.get('cleanup_proven') is True and t.get('exception_type') is None and not t.get('exception_frames'))
        result.update(run_id=r.get('run_id'),attempt_id=r.get('attempt_id'),outer_session_id=r.get('outer_session_id'),child_session_ids=children,native_thread_sha256s=sessions,shared_grant_id=shared.get('grant_id'),actual_model_id='gpt-6.1-sol' if wire_valid else None,actual_parameters=dict(PARAMETERS) if wire_valid else None,native_process_count=len(rows),actual_phase_process_count=len(rows),role_inference_observations=observations,remaining_parent_seconds_at_review_start=rows[1].get('remaining_parent_seconds_at_start') if len(rows)==2 else None,per_role_gateway_request_counts=None,per_role_gateway_request_counts_scope='not_observed',first_stage_hard_limit_seconds=None,shared_parent_seconds=900)
        if not issues:result.update(status='verified',mechanism_complete=True)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,IndexError,UnicodeError,OverflowError,RecursionError,StopIteration,SyntaxError):
        _require(issues,'malformed_codex_low_review_evidence',False)
    return result
