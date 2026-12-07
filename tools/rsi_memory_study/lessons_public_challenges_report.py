"""Archived, source-admitted context proof for the explicit lessons workflow.

All executable-input hashes are recomputed from the frozen public query,
source-derived frame, versioned role suffixes and actual baseline host packet.
Archive Python is parsed as data, never executed. Legacy memory exposure stays
NONE. Native-argument inclusion is distinct from provider visibility or use.
"""
from __future__ import annotations

import ast
import base64
from functools import lru_cache
import inspect
import json
import os
from pathlib import Path
from types import SimpleNamespace
import re

from tools.rsi_memory_study import public_challenges_report as common

SCHEMA='rsi-memory-v1.lessons-public-challenge-proof/v1'
WORKFLOW_ID='codex-lessons-public-challenges-v1'
TOKENIZER_ID='tiktoken-0.9.0/o200k_base-proxy-not-provider-billing'
EXTRA_HELPERS=('lessons_public_challenges_report.py','workflow_lesson_context.py','transferable_lessons.py','lesson_stage.py','legacy_source.py','source_evidence.py')
EXTRA_MODULES=('experiment_orchestrator/memory_probe_codex_lessons_challenge_workflow.py','experiment_orchestrator/memory_probe_workflow_lesson_context.py','experiment_orchestrator/memory_probe_agent_policy.py','experiment_orchestrator/memory_probe_memory_v2.py')
_PACKET_INTERPRETATION='These are executed public challenges, not oracles. Judge each omission against the original public contract; unsupported or inapplicable cases need not pass. Do not weaken the original contract or existing tests.'


class _Syntax:
    """Evaluate only finite literal expressions used in archived definitions."""
    def __init__(self,raw,name,env=None):
        self.raw=raw;self.name=name;self.text=raw.decode();self.tree=ast.parse(self.text);self.env=dict(env or {})
    def value(self,n):
        if isinstance(n,ast.Constant):return n.value
        if isinstance(n,ast.Name):return self.env[n.id]
        if isinstance(n,ast.BinOp) and isinstance(n.op,ast.Add):return self.value(n.left)+self.value(n.right)
        if isinstance(n,ast.BinOp) and isinstance(n.op,ast.Mult):return self.value(n.left)*self.value(n.right)
        if isinstance(n,(ast.List,ast.Tuple,ast.Set)):
            values=[self.value(x) for x in n.elts];return tuple(values) if isinstance(n,ast.Tuple) else set(values) if isinstance(n,ast.Set) else values
        if isinstance(n,ast.Dict):
            result={}
            for k,v in zip(n.keys,n.values):
                if k is None:result.update(self.value(v))
                else:result[self.value(k)]=self.value(v)
            return result
        if isinstance(n,ast.Attribute) and isinstance(n.value,ast.Name) and type(self.env.get(n.value.id)) is SimpleNamespace:
            return getattr(self.env[n.value.id],n.attr)
        if isinstance(n,ast.Call):
            args=[self.value(x) for x in n.args];kwargs={k.arg:self.value(k.value) for k in n.keywords}
            if isinstance(n.func,ast.Name):
                name=n.func.id
                functions={'len':len,'dict':dict,'tuple':tuple,'sorted':sorted,'frozenset':frozenset}
                if name in functions:return functions[name](*args,**kwargs)
                if name=='_sha':return common._sha(args[0])
                if name=='_canonical':return common._bytes(args[0]) if self.name=='public_checker_challenges.py' else common._canonical(args[0])
                if callable(self.env.get(name)):return self.env[name](*args,**kwargs)
            if isinstance(n.func,ast.Attribute):
                attr=n.func.attr
                if attr=='encode':return self.value(n.func.value).encode(*args,**kwargs)
                if attr=='join':return self.value(n.func.value).join(*args)
                if attr=='hexdigest' and isinstance(n.func.value,ast.Call) and isinstance(n.func.value.func,ast.Attribute) and n.func.value.func.attr=='sha256':return self.value(n.func.value)
                if isinstance(n.func.value,ast.Name) and n.func.value.id=='hashlib' and attr=='sha256':return common._sha(*args)
                if isinstance(n.func.value,ast.Name) and n.func.value.id=='json' and attr=='dumps':return json.dumps(*args,**kwargs)
                if isinstance(n.func.value,ast.Name) and type(self.env.get(n.func.value.id)) is SimpleNamespace:
                    fn=getattr(self.env[n.func.value.id],attr)
                    if callable(fn):return fn(*args,**kwargs)
        raise ValueError('unsupported archived constant expression')
    def constant(self,name):
        for n in self.tree.body:
            if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id==name for t in n.targets):
                self.env[name]=self.value(n.value);return self.env[name]
        raise ValueError('archived definition missing')
    def function(self,name):return next(n for n in self.tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
    def returns(self,name):return self.value(next(n.value for n in self.function(name).body if isinstance(n,ast.Return)))


def _archive(directory,stage,seal,issues):
    implementation,_=common._read(directory/stage/'implementation.json',directory,issues,'workflow_implementation_missing')
    implementation=common._object(implementation);files=common._object(implementation.get('files'));helpers=common._object(seal.get('execution_helpers'));values={}
    modules=(*EXTRA_MODULES,'experiment_orchestrator/memory_probe_codex_challenge_workflow.py','execution/public_checker_challenges.py','execution/test_first_host_witness.py')
    for relative in modules:
        raw,_=common._read(directory/stage/'implementation-source'/relative,directory,issues,'workflow_archive_missing',json_value=False)
        common._require(issues,'workflow_archive_hash_invalid',raw is not None and common._sha(raw)==files.get(relative) and common._hash(files.get(relative)))
        if raw is not None:values[Path(relative).name]=raw
    for name in EXTRA_HELPERS:
        raw,_=common._read(directory/name,directory,issues,'workflow_helper_missing',json_value=False)
        common._require(issues,'workflow_helper_hash_invalid',raw is not None and common._sha(raw)==helpers.get(name) and common._hash(helpers.get(name)))
        if raw is not None:values[name]=raw
    return values


class _HostResult:
    def __init__(self,receipt):self.receipt=receipt
    @property
    def mechanism_eligible(self):
        p=self.receipt
        return (p['workspace_unchanged'] is True and p['registered_test_paths_batch_unchanged'] is True
            and p['registered_test_paths_unchanged'] is True and p['variant_manifest']['has_assert'] is True
            and bool(p['variant_manifest']['variants']) and all(all(r[k] is True for k in ('process_reaped','streams_drained','process_group_quiescent')) for r in p['results'])
            and p['results'][0]['classification']==('assertion_failure' if p['request']['stage']=='baseline' else 'pass'))
    @property
    def public_report(self):
        p=self.receipt
        packet={'schema':'rsi-memory-v1.public-checker-challenge-packet/v1','stage':p['request']['stage'],'spec_sha256':p['spec_sha256'],'checker_sha256':p['request']['checker_sha256'],
            'variant_manifest_sha256':p['variant_manifest_sha256'],'variants':p['variant_manifest']['variants'],
            'results':[{k:r[k] for k in ('variant_id','classification','exception_type','system_exit_code','exit_code','timed_out','stdout','stderr','stdout_truncated','stderr_truncated')} for r in p['results']],
            'interpretation':_PACKET_INTERPRETATION}
        return common._bytes(packet).decode()


class _Host:
    """Version-one structural reader using constants from the sealed runner."""
    def __init__(self,syntax):
        self.env=syntax.env;self.PUBLIC_CHECKER_RUNNER_SHA256=self.env['PUBLIC_CHECKER_RUNNER_SHA256'];self.PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256=self.env['PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256']
    def PublicCheckerChallengeRequest(self,**fields):
        if set(fields)!={'run_id','attempt_id','stage','checker_sha256','expected_manifest_sha256','spec_sha256'} or fields['stage'] not in ('baseline','final') or not all(type(fields[k]) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}',fields[k]) for k in ('run_id','attempt_id')) or not common._hash(fields['checker_sha256']) or fields['spec_sha256']!=self.PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256 or ((fields['expected_manifest_sha256'] is None) is not (fields['stage']=='baseline')) or fields['expected_manifest_sha256'] is not None and not common._hash(fields['expected_manifest_sha256']):raise ValueError('finite archived host request differs')
        def as_dict(*,remaining_seconds):
            if not common._number(remaining_seconds) or not 0<remaining_seconds<=900:raise ValueError('finite remaining host budget required')
            return {'schema':self.env['REQUEST_SCHEMA'],**fields,'remaining_seconds':remaining_seconds}
        return SimpleNamespace(as_dict=as_dict)
    def build_public_checker_process_arguments(self,request,*,remaining_seconds):
        return (self.env['PYTHON_PATH'],'-I','-c',self.env['PUBLIC_CHECKER_RUNNER_SOURCE'],common._bytes(request.as_dict(remaining_seconds=remaining_seconds)).decode())
    def PublicCheckerChallengeResult(self,receipt):
        self.validate_public_checker_receipt(receipt);return _HostResult(receipt)
    def validate_public_checker_receipt(self,p):
        e=self.env
        if type(p) is not dict or set(p)!=set(e['_RECEIPT_FIELDS'])|set(e['PUBLIC_CHECKER_PORT_RECEIPT_FIELDS']) or p.get('schema')!=e['RECEIPT_SCHEMA']:raise ValueError('archived host receipt shape differs')
        req=p['request'];request=self.PublicCheckerChallengeRequest(**{k:req[k] for k in ('run_id','attempt_id','stage','checker_sha256','expected_manifest_sha256','spec_sha256')})
        if req!=request.as_dict(remaining_seconds=req['remaining_seconds']) or p['request_sha256']!=common._canonical(req) or p['runner_source_sha256']!=self.PUBLIC_CHECKER_RUNNER_SHA256 or p['spec_sha256']!=self.PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256:raise ValueError('archived host identity differs')
        m=p['variant_manifest'];variants=common._objects(m.get('variants'));rows=common._objects(p['results']);pre=p['precommit'];spec=e['PUBLIC_CHECKER_CHALLENGE_SPEC']
        if m.get('schema')!=e['MANIFEST_SCHEMA'] or m.get('checker_sha256')!=req['checker_sha256'] or not common._int(m.get('checker_bytes'),1,65536) or type(m.get('has_assert')) is not bool or not common._int(m.get('explicit_keyword_candidates')) or not common._int(m.get('variant_limit'),8,8) or len(variants)!=min(8,m['explicit_keyword_candidates']) or len(rows)!=len(variants)+1 or [r.get('variant_id') for r in rows]!=['original']+[v.get('variant_id') for v in variants] or p['variant_manifest_sha256']!=common._canonical(m) or pre.get('variant_manifest')!=m or pre.get('variant_manifest_sha256')!=p['variant_manifest_sha256'] or pre.get('request_sha256')!=p['request_sha256'] or req['expected_manifest_sha256'] not in (None,p['variant_manifest_sha256']):raise ValueError('archived host manifest differs')
        if set(m)!={'schema','checker_sha256','checker_bytes','original_ast_sha256','has_assert','explicit_keyword_candidates','variant_limit','variants'} or set(pre)!={'schema','request_sha256','variant_manifest','variant_manifest_sha256','committed_monotonic','workspace_before_sha256','parse_error','registered_test_paths_manifest_sha256'} or pre['schema']!='rsi-memory-v1.public-checker-challenge-precommit/v1' or pre['workspace_before_sha256']!=p['workspace_before_sha256'] or pre['parse_error'] not in (None,'SyntaxError','UnicodeDecodeError','ValueError','RecursionError') or not common._int(p['host_batch_process_count'],1,1):raise ValueError('archived host precommit shape differs')
        tests=p['registered_test_paths_manifest']
        if type(tests) is not dict or len(tests)>10000 or p['registered_test_paths_scope']!='registered test-path policy only; test/tests directory segments and test_*.py/*_test.py':raise ValueError('archived host test manifest differs')
        for path,identity in tests.items():
            parts=path.split('/') if type(path) is str else []
            if not parts or path.startswith('/') or any(x in ('','.','..') for x in parts) or not (any(x in ('test','tests') for x in parts) or parts[-1].startswith('test_') and parts[-1].endswith('.py') or parts[-1].endswith('_test.py')) or type(identity) is not dict or set(identity)!={'sha256','bytes','mode'} or not common._hash(identity['sha256']) or not common._int(identity['bytes'],0,16777216) or not common._int(identity['mode'],0,4095):raise ValueError('archived host test-path identity differs')
        for index,v in enumerate(variants,1):
            if v.get('variant_id')!=f'delete-keyword-{index:02d}' or v.get('operation')!='delete_one_explicit_call_keyword' or not common._int(v.get('keyword_index')) or type(v.get('call_position')) is not list or len(v['call_position'])!=4 or not all(common._int(x) for x in v['call_position']) or not all(common._hash(v.get(k)) for k in ('source_sha256','keyword_name_sha256','ast_sha256')) or not common._int(v.get('source_bytes'),1,131072):raise ValueError('archived host mutation differs')
        if p['bwrap_path']!=spec['bwrap_path'] or p['bwrap_sha256']!=spec['bwrap_sha256'] or p['python_path']!=spec['python_path'] or p['sandbox_policy']!=spec['sandbox_policy'] or p['classification_scope']!=spec['classification_scope'] or p['author_runtime_readonly_proven'] is not False or p['mutants_are_oracles'] is not False or not all(type(p[k]) is bool for k in ('workspace_unchanged','registered_test_paths_batch_unchanged','registered_test_paths_unchanged')) or p['workspace_unchanged'] is not (p['workspace_before_sha256']==p['workspace_after_sha256']) or not all(common._hash(p[k]) for k in ('workspace_before_sha256','workspace_after_sha256')) or p['registered_test_paths_manifest_sha256']!=common._canonical(p['registered_test_paths_manifest']) or pre['registered_test_paths_manifest_sha256']!=p['registered_test_paths_manifest_sha256']:raise ValueError('archived host isolation differs')
        identities=[(m['checker_sha256'],m['checker_bytes'])]+[(v['source_sha256'],v['source_bytes']) for v in variants]
        for r,identity in zip(rows,identities):
            cat=r.get('classification')
            if set(r)!=set(e['_RESULT_FIELDS']) or (r['source_sha256'],r['source_bytes'])!=identity or cat not in ('pass','assertion_failure','exception','system_exit','timeout','unclassified_exit','not_run_deadline') or type(r['timed_out']) is not bool or (cat=='timeout') is not r['timed_out'] or not all(type(r[k]) is bool for k in ('process_reaped','streams_drained','process_group_quiescent')):raise ValueError('archived host check differs')
            if r['exit_code'] is not None and type(r['exit_code']) is not int or r['system_exit_code'] is not None and type(r['system_exit_code']) is not int or cat=='exception' and (type(r['exception_type']) is not str or not r['exception_type'].isidentifier() or len(r['exception_type'])>128):raise ValueError('archived host exit metadata differs')
            if cat in ('pass','assertion_failure','exception','system_exit') and r['exit_code']!={'pass':0,'assertion_failure':1,'exception':2,'system_exit':3}[cat] or cat=='assertion_failure' and r['exception_type']!='AssertionError' or cat=='system_exit' and r['exception_type']!='SystemExit' or cat=='pass' and (r['exception_type'] is not None or r['system_exit_code'] is not None):raise ValueError('archived host classification differs')


def _frozen_apis(raws,request):
    p=_Syntax(raws['memory_probe_agent_policy.py'],'memory_probe_agent_policy.py')
    for name in ('CONTRACT_CONTRASTS_POLICY_ID','CONTRACT_CONTRASTS_POLICY_TEXT','CONTRACT_CONTRASTS_POLICY_SHA256','CONTRACT_CONTRASTS_POLICY_SELECTION','CONTRACT_CONTRASTS_POLICY_SUFFIX','_NONE_EXPERIENCE_FRAME','_CLAUDE_LOW_PY39_GUIDANCE','_NONE_RENDERING_SEPARATOR','NONE_RENDERING_ID','_NONE_RENDERING_DEFINITION','NONE_RENDERING_SELECTION'):p.constant(name)
    w=_Syntax(raws['test_first_host_witness.py'],'test_first_host_witness.py')
    for name in ('CHECKER_RELATIVE_PATH','_SCOPE','_SPEC'):w.constant(name)
    h=_Syntax(raws['public_checker_challenges.py'],'public_checker_challenges.py')
    for name in ('CHECKER_PATH','PYTHON_PATH','BWRAP_PATH','BWRAP_SHA256','MAX_CHECKER_BYTES','MAX_VARIANTS','MAX_STREAM_BYTES','MAX_CHECK_SECONDS','RECEIPT_SCHEMA','REQUEST_SCHEMA','MANIFEST_SCHEMA','PUBLIC_CHECKER_PORT_RECEIPT_FIELDS','_RECEIPT_FIELDS','_RESULT_FIELDS','_BOOTSTRAP','_RUNNER_MAIN'):h.constant(name)
    fn=h.function('plan_checker_sources');h.env['_MUTATOR_SOURCE']=''.join(h.text.splitlines(keepends=True)[fn.lineno-1:fn.end_lineno])
    h.constant('PUBLIC_CHECKER_CHALLENGE_SPEC');h.constant('PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256')
    h.env['_REQUEST_FIELDS']={'schema','run_id','attempt_id','stage','checker_sha256','expected_manifest_sha256','spec_sha256','remaining_seconds'}
    assignment=next(n.value for n in h.tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='_RUNNER_PRELUDE' for t in n.targets))
    values=h.value(next(n for n in ast.walk(assignment) if isinstance(n,ast.Dict)))
    h.env['_RUNNER_PRELUDE']='\n'.join(f'{k} = {v!r}' for k,v in values.items())
    h.constant('PUBLIC_CHECKER_RUNNER_SOURCE');h.constant('PUBLIC_CHECKER_RUNNER_SHA256')
    old=_Syntax(raws['memory_probe_codex_challenge_workflow.py'],'memory_probe_codex_challenge_workflow.py',p.env)
    old.env['test_first_host_witness_spec']=lambda:w.env['_SPEC']
    for name in ('WORKFLOW_ID','RECEIPT_SCHEMA','CLIENT_ID','PROFILE_ID','IMAGE_ID','PARAMETERS','GUIDANCE','BASE_SUFFIX','CHECKER_PATH','MAX_HOST_REPORT_BYTES','MAX_NATIVE_INPUT_BYTES','MAX_WORKFLOW_RECEIPT_BYTES','HOST_CONTEXT_PREFIX','HOST_CONTEXT_SUFFIX','AUTHOR_TEXT','IMPLEMENTER_TEXT','AUTHOR_SUFFIX','IMPLEMENTER_SUFFIX'):old.constant(name)
    old.env['baseline_descriptor']=lambda:old.returns('baseline_descriptor');old.env['PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256']=h.env['PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256']
    d=_Syntax(raws['memory_probe_workflow_lesson_context.py'],'memory_probe_workflow_lesson_context.py')
    for name in ('CONTEXT_SCHEMA','MANIFEST_SCHEMA','DELIVERY_SCHEMA','VARIANT_ID','MAX_BODY_BYTES','MAX_PROXY_TOKENS','CONTEXT_PREFIX','CONTEXT_SUFFIX'):d.constant(name)
    definition=d.returns('context_definition')
    original=SimpleNamespace(**{k:v for k,v in old.env.items() if k in ('CLIENT_ID','PROFILE_ID','IMAGE_ID','PARAMETERS','GUIDANCE','BASE_SUFFIX','IMPLEMENTER_SUFFIX','HOST_CONTEXT_PREFIX','HOST_CONTEXT_SUFFIX','MAX_HOST_REPORT_BYTES','MAX_NATIVE_INPUT_BYTES','MAX_WORKFLOW_RECEIPT_BYTES','AUTHOR_SUFFIX')},_sha=common._sha,_definition=lambda:old.returns('_definition'))
    new=_Syntax(raws['memory_probe_codex_lessons_challenge_workflow.py'],'memory_probe_codex_lessons_challenge_workflow.py',{'original':original,'context_definition':lambda:definition})
    for name in ('WORKFLOW_ID','RECEIPT_SCHEMA','AUTHOR_APPLICATION_TEXT','AUTHOR_APPLICATION_SUFFIX','AUTHOR_SUFFIX'):new.constant(name)
    configured=old.returns('_definition')
    update=next(n.value for n in new.function('_definition').body if isinstance(n,ast.Expr) and isinstance(n.value,ast.Call) and isinstance(n.value.func,ast.Attribute) and n.value.func.attr=='update')
    configured.update({k.arg:new.value(k.value) for k in update.keywords});selection={'workflow_id':WORKFLOW_ID,'sha256':common._canonical(configured)};configured['sha256']=selection['sha256']
    def describe(value):
        if value!=selection:raise ValueError('archived workflow selection differs')
        return configured
    def validate(config):
        if config.get('agent_workflow')!=selection or config.get('native_client')!=common.CLIENT_ID or config.get('profile_id')!=common.PROFILE_ID or type(config.get('native_client_solver_lock')) is not dict or any(k in config for k in ('agent_policy','none_prompt_rendering','source_package','task_environment','capture_format')) or config.get('source_trace',False) is not False or type(config.get('workflow_context')) is not dict or type(config.get('cells')) is not list or not 1<=len(config['cells'])<=12:raise ValueError('finite frozen workflow configuration differs')
        for q in config['cells']:
            if type(q) is not dict or q.get('arm')!='none' or q.get('role') not in ('calibration','target') or any(k in q for k in ('memory','memory_control')) or not ((q.get('scenario_id'),q.get('task_id'))==('swe-context-sympy-10','rel-19484') or q.get('scenario_id')=='memory-probe-synthetic-v2'):raise ValueError('finite frozen workflow assignment differs')
    api=SimpleNamespace(**{k:getattr(original,k) for k in ('BASE_SUFFIX','IMPLEMENTER_SUFFIX','HOST_CONTEXT_PREFIX','HOST_CONTEXT_SUFFIX','MAX_HOST_REPORT_BYTES','MAX_NATIVE_INPUT_BYTES','MAX_WORKFLOW_RECEIPT_BYTES')},AUTHOR_SUFFIX=new.env['AUTHOR_SUFFIX'],RECEIPT_SCHEMA=new.env['RECEIPT_SCHEMA'],baseline_descriptor=lambda:old.returns('baseline_descriptor'),workflow_selection=lambda:selection,workflow_descriptor=describe,validate_workflow_config=validate)
    return api,_Host(h),d,configured


@lru_cache(maxsize=1)
def _local_encoding():
    import tiktoken
    from tiktoken_ext import openai_public
    if tiktoken.__version__!='0.9.0':raise ValueError('frozen proxy tokenizer version differs')
    cache_directory = os.environ.get("TIKTOKEN_CACHE_DIR")
    if cache_directory:
        cache_root = Path(cache_directory)
    else:
        cache_root = Path(__file__).resolve().parents[2] / "artifacts/memory-probe-v2/tokenizer/encoding-cache"
    path = cache_root / "fb374d419588a4632f3f557e76b4b70aebbca790"
    raw=path.read_bytes()
    if common._sha(raw)!='446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d':raise ValueError('frozen proxy tokenizer data differs')
    ranks={base64.b64decode(token):int(rank) for token,rank in (line.split() for line in raw.splitlines() if line)}
    def local_ranks(url,*,expected_hash):
        if url!='https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken' or expected_hash!=common._sha(raw):raise ValueError('proxy tokenizer constructor differs')
        return ranks
    syntax=_Syntax(inspect.getsource(openai_public.o200k_base).encode(),'tokenizer',{'load_tiktoken_bpe':local_ranks,'ENDOFTEXT':openai_public.ENDOFTEXT,'ENDOFPROMPT':openai_public.ENDOFPROMPT})
    function=syntax.function('o200k_base')
    for node in function.body:
        if isinstance(node,ast.Assign):syntax.env[node.targets[0].id]=syntax.value(node.value)
    return tiktoken.Encoding(**syntax.returns('o200k_base'))


def _encode(text):
    return _local_encoding().encode(text,disallowed_special=())


def _strict_source_card(source_root,provenance,row,descriptor,descriptor_sha):
    from tools.rsi_memory_study.source_evidence import admit_transferable_source_memory
    return admit_transferable_source_memory(source_root,provenance['relative_path'],provenance['sha256'],target_scenario_id=row['scenario_id'],target_task_id=row['task_id'],arm='matched',declared_edges_path=descriptor,expected_descriptor_sha256=descriptor_sha)


def _context(directory,root,request,plan,assignment,seal,raws,d,configured,issues):
    index,raw=common._read(directory/'workflow-context-index.json',directory,issues,'workflow_context_index_missing')
    index=common._object(index);spec=common._object(request.get('workflow_context'));notes=common._object(plan.get('notes'))
    common._require(issues,'workflow_context_index_invalid',set(index)=={'schema','workflow_id','context_config','cells','discovery_descriptor_sha256','legacy_memory_assigned'} and index.get('schema')=='rsi-memory-v1.workflow-context-index/v1' and index.get('workflow_id')==WORKFLOW_ID and index.get('context_config')==spec and index.get('legacy_memory_assigned') is False and raw is not None and notes.get('workflow_context_index_sha256')==common._sha(raw) and set(common._object(index.get('cells')))=={q['cell_id'] for q in request.get('cells',[])})
    ref=common._object(common._object(index.get('cells')).get(assignment['cell_id']));relative='workflow-contexts/'+assignment['cell_id']+'/manifest.json'
    common._require(issues,'workflow_context_manifest_reference_invalid',set(ref)=={'path','sha256'} and ref.get('path')==relative and common._hash(ref.get('sha256')))
    manifest,manifest_raw=common._read(directory/relative,directory,issues,'workflow_context_manifest_missing',limit=1048576);manifest=common._object(manifest)
    common._require(issues,'workflow_context_manifest_invalid',set(manifest)=={'schema','cell_id','scenario_id','task_id','actual_arm','assignment','public_task_sha256','files','source_admission','render','resolved','implementation'} and manifest_raw is not None and common._sha(manifest_raw)==ref.get('sha256') and manifest.get('schema')=='rsi-memory-v1.workflow-lesson-context-manifest/v1' and manifest.get('cell_id')==assignment['cell_id'] and manifest.get('scenario_id')==assignment['scenario_id'] and manifest.get('task_id')==assignment['task_id'] and manifest.get('actual_arm')=='none' and manifest.get('assignment')==spec)
    mode=spec.get('mode');none=mode=='none'
    common._require(issues,'workflow_context_assignment_invalid',spec=={'mode':'none'} if none else set(spec)=={'mode','variant_id','cards','max_bytes','max_tokens'} and mode=='lesson' and spec.get('variant_id')=='transferable-lesson-v2' and common._int(spec.get('max_bytes'),6000,6000) and common._int(spec.get('max_tokens'),2048,2048) and type(spec.get('cards')) is list and len(spec['cards'])==1)
    expected_files={'public-task.txt'} if none else {'public-task.txt','card-0.json','source-admissions.json','render.json','body.txt'}
    files=common._object(manifest.get('files'));common._require(issues,'workflow_context_file_inventory_invalid',set(files)==expected_files)
    archived={};prefix=directory/relative
    for name in expected_files:
        data,_=common._read(prefix.parent/name,directory,issues,'workflow_context_file_missing',json_value=False,limit=1048576 if name!='body.txt' else 6000)
        if data is not None:archived[name]=data
        common._require(issues,'workflow_context_file_hash_invalid',data is not None and common._hash(files.get(name)) and common._sha(data)==files.get(name))
    common._require(issues,'workflow_context_file_inventory_invalid',set(p.name for p in prefix.parent.iterdir())==expected_files|{'manifest.json'})
    public=archived.get('public-task.txt',b'');public_sha=common._sha(public)
    common._require(issues,'workflow_context_public_query_invalid',bool(public) and public_sha==manifest.get('public_task_sha256'))
    definition=d.returns('context_definition');frame_prefix=d.env['CONTEXT_PREFIX'];frame_suffix=d.env['CONTEXT_SUFFIX']
    expected_impl={'context_module_sha256':common._sha(raws['memory_probe_workflow_lesson_context.py']),'stage_helper_sha256':common._sha(raws['workflow_lesson_context.py']),'source_evidence_helper_sha256':common._sha(raws['source_evidence.py']),'renderer_helper_sha256':common._sha(raws['transferable_lessons.py']),'lesson_module_sha256':common._sha(raws['memory_probe_memory_v2.py']),'definition_sha256':common._canonical(definition),'frame_sha256':common._sha(frame_prefix+frame_suffix)}
    common._require(issues,'workflow_context_implementation_invalid',manifest.get('implementation')==expected_impl and configured.get('workflow_context_definition')==definition)
    body='';bank=None;selected=[];selected_hashes=[];admission_sha=None;render_sha=None;status='not_assigned'
    if none:
        common._require(issues,'none_workflow_context_metadata_invalid',manifest.get('source_admission') is None and manifest.get('render') is None)
    else:
        provenance=common._object(spec['cards'][0]);parts=Path(provenance.get('root','')).parts;card_relative=Path(provenance.get('relative_path',''))
        common._require(issues,'workflow_source_provenance_invalid',set(provenance)=={'root','relative_path','sha256'} and parts[:2]==('artifacts','rsi-memory-v1') and len(parts)>2 and not Path(provenance['root']).is_absolute() and '..' not in parts and not card_relative.is_absolute() and '..' not in card_relative.parts and 'memories' in card_relative.parts and common._hash(provenance.get('sha256')))
        project_root=next((candidate for candidate in (root,*root.parents) if (candidate/'artifacts/rsi-memory-v1').is_dir()),root)
        source_root=project_root/provenance['root'];original,_=common._read(source_root/card_relative,project_root,issues,'workflow_source_card_missing',json_value=False,limit=1048576)
        common._require(issues,'workflow_source_card_archive_invalid',original is not None and original==archived.get('card-0.json'))
        descriptor_sha=index.get('discovery_descriptor_sha256');descriptor=directory/'discovery-descriptor.json'
        descriptor_raw,_=common._read(descriptor,directory,issues,'workflow_source_descriptor_missing',json_value=False)
        common._require(issues,'workflow_source_descriptor_invalid',descriptor_raw is not None and common._hash(descriptor_sha) and common._sha(descriptor_raw)==descriptor_sha)
        card,proof=_strict_source_card(source_root,provenance,assignment,descriptor,descriptor_sha)
        admission=json.loads(archived['source-admissions.json']);admission_sha=common._canonical(admission)
        common._require(issues,'workflow_source_admission_invalid',admission=={'schema':'rsi-memory-v1.transferable-bank-admission/v2','cards':[proof]} and proof.get('source_memory_sha256')==card.content_sha256==provenance['sha256'] and proof.get('source_task_id')==card.source_task_id!=assignment['task_id'] and proof.get('source_revision')==card.source_revision and proof.get('source_memory_file')==provenance['relative_path'] and proof.get('arm')=='matched' and proof.get('capture_format')=='transferable-lesson-v2' and proof.get('selection_rule')=='public_concept_overlap' and proof.get('audience')=='harness_only_never_writer' and proof.get('descriptor_sha256')==descriptor_sha and all(proof.get(k) is True for k in ('source_target_passed','source_regression_passed','source_cleanup_proven','source_capture_candidate_unchanged')))
        lesson=_Syntax(raws['memory_probe_memory_v2.py'],'memory_probe_memory_v2.py');protocol=lesson.constant('_APPLICATION_PROTOCOL')
        pattern_node=next(n.value for n in lesson.tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='_TOKEN_PATTERN' for t in n.targets));pattern=re.compile(ast.literal_eval(pattern_node.args[0]));tokens=set()
        for token in pattern.findall(public.decode()):
            lowered=token.lower();tokens.add(lowered);tokens.update(part for part in lowered.split('_') if len(part)>=3)
        hits=[concept for concept in card.concepts if (parts:=concept.split('.')) and all(part.lower() in tokens for part in parts if part)]
        body_assignment=next(n.value for n in lesson.function('render_lessons_prompt').body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='prompt' for t in n.targets))
        while isinstance(body_assignment,ast.BinOp):body_assignment=body_assignment.left
        header=ast.literal_eval(body_assignment);content=card.to_dict();content['matched_concepts']=hits
        candidate=header+protocol+common._bytes([content]).decode() if hits else ''
        fits=bool(hits) and len(candidate.encode())<=6000 and len(_encode(candidate))<=2048
        body=candidate if fits else '';selected=[card.memory_id] if fits else [];selected_hashes=[card.content_sha256] if fits else []
        reason=None if fits else 'zero_concept_overlap' if not hits else 'budget'
        bank=common._canonical([{'memory_id':card.memory_id,'source_task_id':card.source_task_id,'source_revision':card.source_revision,'card_sha256':card.content_sha256}])
        record={'memory_id':card.memory_id,'source_task_id':card.source_task_id,'source_revision':card.source_revision,'card_sha256':card.content_sha256,'matched_concepts':hits,'selected':fits,'exclusion_reason':reason}
        expected_metadata={'schema_version':'rsi-memory-v1.transferable-lessons-render/v2','variant_id':'transferable-lesson-v2','body_sha256':common._sha(body),'bank_sha256':bank,'public_task_sha256':public_sha,'renderer_sha256':expected_impl['renderer_helper_sha256'],'lesson_module_sha256':expected_impl['lesson_module_sha256'],'tokenizer_id':TOKENIZER_ID,'token_count_kind':'caller_frozen_proxy_not_provider_billing','proxy_tokens':len(_encode(body)),'byte_count':len(body.encode()),'max_bytes':6000,'max_tokens':2048,'max_selected_cards':2,'exposed':fits,'truncated':False,'admitted_cards':[record],'selected_memory_ids':selected,'selected_card_sha256s':selected_hashes,'dropped_zero_overlap_ids':[card.memory_id] if reason=='zero_concept_overlap' else [],'dropped_budget_ids':[card.memory_id] if reason=='budget' else [],'dropped_selection_limit_ids':[]}
        metadata=json.loads(archived['render.json']);render_sha=common._canonical(metadata)
        common._require(issues,'workflow_source_render_recomputation_invalid',metadata==expected_metadata and archived['body.txt']==body.encode())
        expected_render={'file':'render.json','metadata_sha256':render_sha,'variant_id':'transferable-lesson-v2','body_file':'body.txt','body_sha256':common._sha(body),'bank_sha256':bank,'selected_memory_ids':selected,'selected_card_sha256s':selected_hashes,'byte_count':len(body.encode()),'proxy_tokens':len(_encode(body)),'max_bytes':6000,'max_tokens':2048,'tokenizer_id':TOKENIZER_ID}
        common._require(issues,'workflow_source_render_manifest_invalid',manifest.get('render')==expected_render and manifest.get('source_admission')=={'file':'source-admissions.json','canonical_sha256':admission_sha,'selection_label':'matched','selection_label_scope':'source-selection-only-not-experiment-arm'})
        status='selected' if fits else 'abstained'
    frame=frame_prefix+body+frame_suffix if body else ''
    resolved={'mode':mode,'selection_status':status,'body_sha256':common._sha(body),'body_bytes':len(body.encode()),'context_sha256':common._sha(frame),'context_bytes':len(frame.encode()),'delivery_scope':'native_argument_inclusion','provider_user_message_observation':'not_observed','model_application':'unknown'}
    common._require(issues,'workflow_context_resolution_invalid',manifest.get('resolved')==resolved)
    metadata={'schema':'rsi-memory-v1.workflow-lesson-context/v1','mode':mode,'selection_status':status,'assigned':not none,'selected':bool(selected),'public_task_sha256':public_sha,'manifest_path':relative,'manifest_sha256':ref.get('sha256'),'variant_id':None if none else 'transferable-lesson-v2','body_sha256':common._sha(body),'body_bytes':len(body.encode()),'context_sha256':common._sha(frame),'context_bytes':len(frame.encode()),'bank_sha256':bank,'selected_memory_ids':selected,'selected_card_sha256s':selected_hashes,'source_admission_sha256':admission_sha,'render_metadata_sha256':render_sha,'definition_sha256':common._canonical(definition),'delivery_scope':'native_argument_inclusion','provider_user_message_observation':'not_observed','model_application':'unknown'}
    return public,frame,metadata


def verify_lessons_public_challenge_chain(*,assignment,actual,telemetry,directory,root,seal,variant,request=None,plan=None,verified_budget=None):
    issues=[];observation={'status':'unproven','legacy_memory_assigned':False,'native_argument_inclusion':None,'provider_user_message_observation':'not_observed','model_attention':'unknown','model_application':'unknown'}
    failure={'schema':SCHEMA,'workflow_id':WORKFLOW_ID,'status':'unproven','evidence_issues':issues,'mechanism_eligible':None,'eligibility_reasons':['unobserved'],'workflow_context_observation':observation,'target_pass':common._object(actual).get('target_pass'),'regression_pass':common._object(actual).get('regression_pass')}
    try:
        directory,root=Path(directory),Path(root);assignment,request,plan,seal,telemetry=map(common._object,(assignment,request,plan,seal,telemetry));stage=request.get('stage')
        if not directory.resolve().is_relative_to(root.resolve()) or not all(type(v) is str and common._COMPONENT.fullmatch(v) for v in (stage,assignment.get('cell_id'),assignment.get('scenario_id'),assignment.get('task_id'))):raise ValueError('finite archive identity required')
        raws=_archive(directory,stage,seal,issues);api,host,d,configured=_frozen_apis(raws,request)
        public,frame,metadata=_context(directory,root,request,plan,assignment,seal,raws,d,configured,issues)
        workflow_file,workflow_raw=common._read(directory/'agent-workflow.json',directory,issues,'workflow_descriptor_missing')
        common._require(issues,'workflow_descriptor_archive_invalid',workflow_file=={'configured':configured,'application_status':'configured_only_not_application_proof'} and workflow_raw is not None and common._object(plan.get('notes')).get('agent_workflow_descriptor_sha256')==common._sha(workflow_raw) and common._object(plan.get('notes')).get('agent_workflow')==configured)
        def verify_inputs(*,receipt,diagnostics,rows,host_batches,issues):
            common_bytes=public+api.BASE_SUFFIX.encode();baseline=common_bytes+frame.encode()
            common._require(issues,'workflow_context_receipt_join_invalid',receipt.get('workflow_context')==metadata and receipt.get('original_input_sha256')==common._sha(public) and receipt.get('original_input_bytes')==len(public) and receipt.get('common_base_input_sha256')==common._sha(common_bytes) and receipt.get('common_base_input_bytes')==len(common_bytes) and receipt.get('baseline_input_sha256')==common._sha(baseline) and receipt.get('baseline_input_bytes')==len(baseline))
            inputs=[];packet=host_batches[0].public_report if len(host_batches)==2 and host_batches[0] is not None else None
            for index,stage_record in enumerate(common._objects(receipt.get('stages'))):
                suffix=api.AUTHOR_SUFFIX if index==0 else api.IMPLEMENTER_SUFFIX+api.HOST_CONTEXT_PREFIX+(packet or '')+api.HOST_CONTEXT_SUFFIX
                raw=baseline+suffix.encode();pair=common._object(stage_record.get('input_pairing'));row=rows[index*2] if len(rows)>index*2 else {}
                common._require(issues,'workflow_context_complete_native_input_invalid',index<2 and (index==0 or packet is not None) and pair.get('session_start_input_sha256')==pair.get('initial_phase_input_sha256')==row.get('input_sha256')==common._sha(raw) and pair.get('session_start_input_bytes')==pair.get('initial_phase_input_bytes')==row.get('input_bytes')==len(raw))
                inputs.append(common._sha(raw))
            common._require(issues,'workflow_context_actual_two_inputs_missing',len(inputs)==2)
            delivery=common._object(telemetry.get('delivery'))
            common._require(issues,'workflow_context_legacy_exposure_conflated',delivery.get('status')=='not_assigned' and delivery.get('assigned') is False and delivery.get('exposed') is False and delivery.get('memory_sha256') is None)
            return {**metadata,'status':'verified' if not issues else 'unproven','legacy_memory_assigned':False,'historical_memory_exposure':False,'native_argument_inclusion':bool(frame) if not issues else None,'common_base_input_sha256':common._sha(common_bytes),'baseline_input_sha256':common._sha(baseline),'actual_native_argument_sha256s':[common._object(p.get('codex_public_native_argument')).get('input_sha256') for p in common._objects(diagnostics.get('processes'))],'recomputed_native_input_sha256s':inputs,'native_argument_observation_scope':'public_native_argument_not_provider_wire_prompt','provenance':'frozen_source_admission_default_v2_render_and_actual_native_arguments','model_attention':'unknown','model_application':'unknown','provider_user_message_observation':'not_observed'}
        result=common._verify_public_challenge_chain(assignment=assignment,actual=actual,telemetry=telemetry,directory=directory,root=root,seal=seal,variant=variant,request=request,plan=plan,verified_budget=verified_budget,api=api,workflow_id=WORKFLOW_ID,initial_issues=issues,additional_prefix_bytes=len(frame.encode()),input_verifier=verify_inputs,extra_helpers=EXTRA_HELPERS,extra_modules=EXTRA_MODULES,host_api=host)
        result['schema']=SCHEMA
        observation=result.get('workflow_context_observation')
        if type(observation) is dict and result.get('status')!='verified':
            observation.update(status='unproven',native_argument_inclusion=None)
        return result
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError,UnicodeError,OverflowError,RecursionError,ImportError,SyntaxError,StopIteration):
        common._require(issues,'workflow_context_public_evidence_unproven',False)
        return failure
