"""Offline public host-check contracts; these do not qualify bwrap/native use."""
import ast
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import PurePosixPath
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution import public_checker_challenges as checks
from agent_memory_lab.execution.bounded_subprocess import BoundedSubprocessResult
from agent_memory_lab.implementations.execution import production_docker
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.execution import AgentProcessOutputEvidence, AgentProcessStreamCaptureEvidence, AttemptGrantState
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase


SOURCE = b"def value(x, option=True):\n    return x\nassert value(1, option=True) == 2\n"


def test_mutations_are_single_keyword_deletions_and_deterministic():
    source = b"assert outer(inner(1, enabled=True), alpha=2, **mapping, beta=3) == 1\n"
    manifest, digest, sources = checks.plan_checker_sources(source)
    assert (manifest, digest, sources) == checks.plan_checker_sources(source)
    assert len(manifest['variants']) == 3
    assert [v['keyword_name'] for v in manifest['variants']] == ['alpha', 'beta', 'enabled']
    original = ast.parse(source)
    for variant, (_, raw) in zip(manifest['variants'], sources[1:]):
        candidate = deepcopy(original)
        call = next(c for c in ast.walk(candidate) if isinstance(c, ast.Call) and
                    [c.lineno, c.col_offset, c.end_lineno, c.end_col_offset] == variant['call_position'])
        del call.keywords[variant['keyword_index']]
        assert ast.dump(ast.parse(raw), include_attributes=False) == ast.dump(candidate, include_attributes=False)
        assert variant['source_sha256'] == hashlib.sha256(raw).hexdigest()


def test_eight_variant_cap_and_starstar_abstention():
    manifest, _, sources = checks.plan_checker_sources(b'assert f(' + b','.join(('k%d=True' % i).encode() for i in range(12)) + b')\n')
    assert manifest['explicit_keyword_candidates'] == 12 and len(manifest['variants']) == 8
    assert len(sources) == 9
    no_keywords, _, only_original = checks.plan_checker_sources(b'assert f(**mapping)\n')
    assert no_keywords['variants'] == [] and len(only_original) == 1


@pytest.mark.parametrize('source', [b'', b'\x00', b'x' * 65537, b'\xff', b'assert ('])
def test_unbounded_or_invalid_checker_is_not_blessed(source):
    with pytest.raises((ValueError, UnicodeError, SyntaxError)):
        checks.plan_checker_sources(source)


def _controller_without_main():
    scope = {}
    exec(compile(checks.PUBLIC_CHECKER_RUNNER_SOURCE.rsplit('\nmain()', 1)[0], '<fixed-runner-test>', 'exec'), scope)
    return scope


@pytest.mark.parametrize('program,classification', [
    (b'assert False\n', 'assertion_failure'),
    (b'raise ValueError("AssertionError")\n', 'exception'),
    (b'raise SystemExit(0)\n', 'system_exit'),
    (b'raise SystemExit(1)\n', 'system_exit'),
    (b'import os; os._exit(0)\n', 'unclassified_exit'),
    (b'print("AssertionError")\n', 'pass'),
    (b'print(\'__AML_PUBLIC_CHECK_RESULT__={"classification":"assertion_failure"}\')\n', 'pass'),
])
def test_actual_bootstrap_classifies_exception_not_text(tmp_path, program, classification):
    scope = _controller_without_main()
    # Explicitly replace the sandbox only for this offline exception-category
    # test; it provides no isolation or production qualification evidence.
    scope['sandbox_argv'] = lambda path: [sys.executable, '-I', '-c', checks._BOOTSTRAP.replace(checks.CHECKER_PATH, path)]
    result = scope['run_one']('original', program, str(tmp_path), time.monotonic() + 2)
    assert result['classification'] == classification
    assert result['process_reaped'] and result['streams_drained'] and result['process_group_quiescent']


def test_real_local_capture_is_capped_and_timeout_is_retained(tmp_path):
    scope = _controller_without_main()
    scope['sandbox_argv'] = lambda path: [sys.executable, '-I', '-c', checks._BOOTSTRAP.replace(checks.CHECKER_PATH, path)]
    result = scope['run_one']('output', b'import os; os.write(1,b"x"*10000)\n', str(tmp_path), time.monotonic()+2)
    assert len(result['stdout'].encode()) == 2048 and result['stdout_bytes'] == 10000
    assert result['stdout_sha256'] == hashlib.sha256(b'x'*10000).hexdigest() and result['stdout_truncated']
    timeout = scope['run_one']('timeout', b'import time; time.sleep(2)\n', str(tmp_path), time.monotonic()+.05)
    assert timeout['classification'] == 'timeout' and timeout['timed_out']
    assert timeout['process_reaped'] and timeout['streams_drained'] and timeout['process_group_quiescent']


def test_fixed_sandbox_has_no_credential_home_or_network_bind():
    scope = _controller_without_main()
    args = scope['sandbox_argv']('/tmp/public-check.py')
    assert '--unshare-all' in args and '--clearenv' in args
    assert args[args.index('--ro-bind')+1:args.index('--ro-bind')+3] == ['/usr', '/usr']
    assert '/credential-store' not in args and '/home/agent' not in args
    assert '--bind' not in args and '--share-net' not in args
    assert '--proc' not in args and args[args.index('/proc')-1] == '--dir'
    assert 'no procfs mount' in checks.PUBLIC_CHECKER_CHALLENGE_SPEC['proc_mount_policy']
    assert ['/workspace', '/workspace'] == args[args.index('/workspace'):args.index('/workspace')+2]
    assert args[args.index('/tmp/public-check.py')+1] == checks.CHECKER_PATH
    assert '/checks/check.py' not in args and '/checks' not in args


_UNITTEST_SCRIPT = b'''import unittest
class PublicFixture(unittest.TestCase):
    def test_body_really_runs(self):
        print("PUBLIC_UNITTEST_BODY_EXECUTED")
        self.assertEqual(2 + 2, 4)
if __name__ == "__main__":
    unittest.main()
'''


def test_runpy_finds_real_unittest_while_old_dictionary_exec_finds_zero(tmp_path):
    path=tmp_path/'public_unittest.py';path.write_bytes(_UNITTEST_SCRIPT)
    # Exact old execution seam, retained solely as a regression control.  It
    # leaves the TestCase in an anonymous dictionary instead of sys.modules.
    old="with open("+repr(str(path))+",'rb') as source:\n    program=compile(source.read(),"+repr(str(path))+",'exec')\nexec(program,{'__name__':'__main__','__file__':"+repr(str(path))+"})"
    legacy=subprocess.run([sys.executable,'-I','-c',old],capture_output=True,text=True,timeout=2)
    assert legacy.returncode==0 and 'Ran 0 tests' in legacy.stderr
    assert 'PUBLIC_UNITTEST_BODY_EXECUTED' not in legacy.stdout
    scope=_controller_without_main()
    scope['sandbox_argv']=lambda p:[sys.executable,'-I','-c',checks._BOOTSTRAP.replace(checks.CHECKER_PATH,p)]
    observed=scope['run_one']('original',_UNITTEST_SCRIPT,str(tmp_path),time.monotonic()+2)
    assert 'Ran 1 test' in observed['stderr']
    assert observed['stdout'].count('PUBLIC_UNITTEST_BODY_EXECUTED')==1
    assert observed['classification']=='system_exit' and observed['exit_code']==3
    assert observed['system_exit_code']==0  # unittest uses sys.exit(False).


@pytest.mark.parametrize('exit_value,normalized', [('False',0),('True',1)])
def test_system_exit_boolean_is_observed_as_integer_without_becoming_pass(tmp_path,exit_value,normalized):
    scope=_controller_without_main()
    scope['sandbox_argv']=lambda p:[sys.executable,'-I','-c',checks._BOOTSTRAP.replace(checks.CHECKER_PATH,p)]
    observed=scope['run_one']('original',('raise SystemExit('+exit_value+')\n').encode(),str(tmp_path),time.monotonic()+2)
    assert observed['classification']=='system_exit' and observed['exit_code']==3
    assert type(observed['system_exit_code'])is int and observed['system_exit_code']==normalized


def test_runpy_preserves_real_main_module_filename_and_argv0(tmp_path):
    scope=_controller_without_main()
    scope['sandbox_argv']=lambda p:[sys.executable,'-I','-c',checks._BOOTSTRAP.replace(checks.CHECKER_PATH,p)]
    script=b'''import __main__, sys
value_defined_in_script = 17
assert __name__ == "__main__"
assert __main__.value_defined_in_script == 17
assert __main__.__file__ == __file__ == sys.argv[0]
assert __file__.endswith("original.py")
print("PUBLIC_SCRIPT_CONTEXT_VERIFIED")
'''
    observed=scope['run_one']('original',script,str(tmp_path),time.monotonic()+2)
    assert observed['classification']=='pass' and observed['exit_code']==0
    assert observed['stdout']=='PUBLIC_SCRIPT_CONTEXT_VERIFIED\n'


def test_runpy_executes_failing_unittest_and_keeps_system_exit_category(tmp_path):
    scope=_controller_without_main()
    scope['sandbox_argv']=lambda p:[sys.executable,'-I','-c',checks._BOOTSTRAP.replace(checks.CHECKER_PATH,p)]
    script=_UNITTEST_SCRIPT.replace(b'self.assertEqual(2 + 2, 4)',b'self.assertEqual(2 + 2, 5)')
    observed=scope['run_one']('original',script,str(tmp_path),time.monotonic()+2)
    assert 'Ran 1 test' in observed['stderr'] and 'FAILED (failures=1)' in observed['stderr']
    assert observed['classification']=='system_exit' and observed['system_exit_code']==1


def _payload(request, remaining=100, *, final_class=None, tests=None):
    req = request.as_dict(remaining_seconds=remaining)
    manifest, digest, sources = checks.plan_checker_sources(SOURCE)
    rows = []
    for ordinal, (ident, source) in enumerate(sources):
        classification = final_class or ('assertion_failure' if request.stage == 'baseline' else 'pass')
        rows.append({'variant_id': ident, 'source_sha256': checks._sha(source), 'source_bytes': len(source),
            'classification': classification, 'exception_type': 'AssertionError' if classification == 'assertion_failure' else None,
            'system_exit_code': None, 'started_monotonic': 2.0+ordinal*.2, 'ended_monotonic': 2.1+ordinal*.2, 'timeout_seconds': 5.0,
            'exit_code': 1 if classification == 'assertion_failure' else 0, 'timed_out': False,
            'process_reaped': True, 'streams_drained': True, 'process_group_quiescent': True,
            'stdout': '', 'stderr': '', 'stdout_bytes': 0, 'stderr_bytes': 0, 'stdout_sha256': checks._sha(b''),
            'stderr_sha256': checks._sha(b''), 'stdout_truncated': False, 'stderr_truncated': False,
            'sandbox_argv_sha256': 'f'*64})
    tests = {} if tests is None else tests
    precommit = {'schema':'rsi-memory-v1.public-checker-challenge-precommit/v1','request_sha256':checks._sha(checks._canonical(req)),
        'variant_manifest':manifest,'variant_manifest_sha256':digest,'committed_monotonic':1.5,
        'workspace_before_sha256':'b'*64,'parse_error':None,'registered_test_paths_manifest_sha256':checks._sha(checks._canonical(tests))}
    return {'schema':checks.RECEIPT_SCHEMA,'request':req,'request_sha256':checks._sha(checks._canonical(req)),
        'spec_sha256':checks.PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256,'runner_source_sha256':None,
        'variant_manifest':manifest,'variant_manifest_sha256':digest,'precommit':precommit,'results':rows,
        'workspace_before_sha256':'b'*64,'workspace_after_sha256':'b'*64,'workspace_unchanged':True,
        'registered_test_paths_manifest':tests,'registered_test_paths_manifest_sha256':checks._sha(checks._canonical(tests)),
        'registered_test_paths_batch_unchanged':True,'registered_test_paths_unchanged':None,
        'registered_test_paths_scope':'registered test-path policy only; test/tests directory segments and test_*.py/*_test.py',
        'started_monotonic':1.0,'ended_monotonic':4.0,'runner_deadline_monotonic':1.0+remaining,
        'runner_clock_scope':'container_monotonic; outer process is bounded by the original host lease deadline',
        'host_batch_process_count':1,'registered_check_count':len(rows),'sandbox_child_process_count':len(rows),'bwrap_path':checks.BWRAP_PATH,
        'bwrap_sha256':checks.BWRAP_SHA256,'python_path':checks.PYTHON_PATH,
        'sandbox_policy':'readonly-visible-workspace-no-network-no-home-no-credentials/v1',
        'classification_scope':'bootstrap-exception-category-not-adversarial-code-or-semantic-attestation',
        'author_runtime_readonly_proven':False,'mutants_are_oracles':False}


def _stdout(payload):
    return checks._canonical(payload['precommit']).decode()+'\n'+checks._canonical(payload).decode()+'\n'


def test_result_is_execution_proof_with_separate_mechanism_eligibility():
    request = checks.PublicCheckerChallengeRequest('run', 'attempt', 'baseline', checks._sha(SOURCE))
    payload = _payload(request)
    result = checks.parse_public_checker_output(_stdout(payload), request, remaining_seconds=100)
    assert result.mechanism_eligible and 'not oracles' in result.public_report
    bad_oracle = checks.parse_public_checker_output(_stdout(_payload(request, final_class='pass')), request, remaining_seconds=100)
    assert not bad_oracle.mechanism_eligible  # still a typed closed batch
    changed = deepcopy(payload); changed['variant_manifest']['variants'].clear()
    with pytest.raises(ValueError): checks.parse_public_checker_output(_stdout(changed), request, remaining_seconds=100)


def test_system_exit_zero_is_not_an_automatic_mechanism_green():
    original=checks.PublicCheckerChallengeRequest('run','attempt','baseline',checks._sha(SOURCE))
    manifest_sha=checks.plan_checker_sources(SOURCE)[1]
    final=replace(original,stage='final',expected_manifest_sha256=manifest_sha)
    payload=_payload(final)
    payload['results'][0].update(classification='system_exit',exception_type='SystemExit',system_exit_code=0,exit_code=3)
    result=checks.parse_public_checker_output(_stdout(payload),final,remaining_seconds=100)
    assert result.receipt['variant_manifest']['has_assert'] is True
    assert result.receipt['variant_manifest']['variants']
    assert not result.mechanism_eligible


@pytest.mark.parametrize('mutation', [
    'extra_top', 'bool_child_count', 'crossed_source', 'wrong_exception_exit', 'fake_assertion_type',
    'missing_lifecycle', 'late_precommit', 'late_child', 'too_much_time', 'oversize_output',
    'path_traversal', 'unknown_sandbox', 'unknown_policy', 'crossed_request',
])
def test_receipt_cannot_promote_crossed_or_unbounded_execution_evidence(mutation):
    request=checks.PublicCheckerChallengeRequest('run','attempt','baseline',checks._sha(SOURCE))
    p=_payload(request)
    if mutation=='extra_top':p['extra']=True
    elif mutation=='bool_child_count':p['sandbox_child_process_count']=True
    elif mutation=='crossed_source':p['results'][1]['source_sha256']='a'*64
    elif mutation=='wrong_exception_exit':p['results'][0]['exit_code']=0
    elif mutation=='fake_assertion_type':p['results'][0]['exception_type']='ValueError'
    elif mutation=='missing_lifecycle':p['results'][0]['process_reaped']=False
    elif mutation=='late_precommit':p['precommit']['committed_monotonic']=3.5
    elif mutation=='late_child':p['results'][0]['ended_monotonic']=5
    elif mutation=='too_much_time':p['results'][0]['timeout_seconds']=6
    elif mutation=='oversize_output':p['results'][0]['stdout']='x'*2049
    elif mutation=='path_traversal':
        p['registered_test_paths_manifest']={'tests/../secret':{'sha256':'a'*64,'bytes':1,'mode':420}}
        p['registered_test_paths_manifest_sha256']=checks._sha(checks._canonical(p['registered_test_paths_manifest']))
        p['precommit']['registered_test_paths_manifest_sha256']=p['registered_test_paths_manifest_sha256']
    elif mutation=='unknown_sandbox':p['sandbox_policy']='read-write'
    elif mutation=='unknown_policy':p['spec_sha256']='a'*64
    else:p['request']['run_id']='crossed'
    with pytest.raises(ValueError):checks.parse_public_checker_output(_stdout(p),request,remaining_seconds=100)


def test_final_registered_test_changes_remain_quality_result_but_ineligible():
    baseline=checks.PublicCheckerChallengeRequest('run','attempt','baseline',checks._sha(SOURCE))
    first=checks.parse_public_checker_output(_stdout(_payload(baseline)),baseline,remaining_seconds=100)
    final=replace(baseline,stage='final',expected_manifest_sha256=first.receipt['variant_manifest_sha256'])
    p=_payload(final,tests={'tests/test_public.py':{'sha256':'d'*64,'bytes':2,'mode':420}})
    result=checks.parse_public_checker_output(_stdout(p),final,remaining_seconds=100,
        baseline_test_manifest_sha256=first.receipt['registered_test_paths_manifest_sha256'])
    assert result.receipt['results'][0]['classification']=='pass'
    assert result.receipt['registered_test_paths_unchanged'] is False and not result.mechanism_eligible


@pytest.mark.parametrize('change', [dict(run_id='other'),dict(stage='final'),dict(spec_sha256='0'*64),dict(checker_sha256='bad')])
def test_exact_request_and_argv_refuse_crossed_or_arbitrary_inputs(change):
    request = checks.PublicCheckerChallengeRequest('run','attempt','baseline',checks._sha(SOURCE))
    with pytest.raises(ValueError):
        altered = replace(request, **change)
        checks.parse_public_checker_output(_stdout(_payload(request)),altered,remaining_seconds=100)
    args = checks.build_public_checker_process_arguments(request,remaining_seconds=100)
    assert checks.is_public_checker_process_arguments(args)
    assert not checks.is_public_checker_process_arguments((checks.PYTHON_PATH,'-c','print(1)'))
    assert not checks.is_public_checker_process_arguments((*args[:3],args[3]+'\n',args[4]))


def _bounded(stdout):
    def evidence(text):
        raw=text.encode();return AgentProcessStreamCaptureEvidence(len(raw),len(raw),checks._sha(raw),False)
    return BoundedSubprocessResult(0,stdout,'',AgentProcessOutputEvidence(4194304,evidence(stdout),evidence(''),False,False,True,True,True))


def _lease(clock, runner):
    profile = SimpleNamespace(provider=AgentProvider.CODEX,
        model_runtime=SimpleNamespace(requested_model_id='gpt-6.1-sol',resolved_model_id='gpt-6.1-sol',
            model_request_parameters=tuple(SimpleNamespace(name=k,value=v)for k,v in {
            'parallel_tool_calls':False,'reasoning_context':'all_turns','reasoning_effort':'medium','verbosity':'low'}.items())),
        sidecar_program=SimpleNamespace(server_source='// aml-codex01591-none-v1\n'))
    return production_docker._ProductionGatewayAgentPhaseLease(activation=SimpleNamespace(),profile=profile,
        learning_phase=LearningWorkPhase.DIAGNOSTIC,probe_effort=LearningPhaseEffort.MEDIUM,
        public_checker_run_id='run',attempt_id='attempt',container_id='container',timeout_seconds=900,
        close_timeout_seconds=2,command_runner=lambda *a:None,agent_process_runner=runner,
        agent_process_output_limit_bytes=4194304,agent_started_monotonic=0,monotonic_clock=lambda:clock[0])


def test_host_port_uses_same_deadline_transcript_and_never_repeats_or_reactivates():
    clock=[10.0];calls=[]
    def runner(command, remaining, *limits):
        args=tuple(command[-5:]);assert checks.is_public_checker_process_arguments(args)
        req=json.loads(args[-1]);calls.append((req['stage'],remaining,req['remaining_seconds']))
        request=checks.PublicCheckerChallengeRequest(**{k:req[k]for k in ('run_id','attempt_id','stage','checker_sha256','expected_manifest_sha256','spec_sha256')})
        clock[0]+=7
        return _bounded(_stdout(_payload(request,req['remaining_seconds'])))
    lease=_lease(clock,runner);request=checks.PublicCheckerChallengeRequest('run','attempt','baseline',checks._sha(SOURCE))
    baseline=lease.execute_public_checker_challenges(request)
    final=lease.execute_public_checker_challenges(replace(request,stage='final',expected_manifest_sha256=baseline.receipt['variant_manifest_sha256']))
    assert calls == [('baseline',890,890),('final',883,883)]
    assert lease.agent_deadline_monotonic == 900 and len(lease._process_transcript)==2
    assert [e.sequence_number for e in lease._process_transcript]==[1,2] and lease._active_request_count==0
    assert final.mechanism_eligible and final.receipt['grant_reactivated']is False
    assert baseline.receipt['host_process_sequence_number']==1
    with pytest.raises(production_docker.DockerExecutionError):lease.execute_public_checker_challenges(request)
    assert len(calls)==2
    # This remains a separate typed operation; raw python is still rejected by
    # the native gateway's original argv validator before any process spawn.
    with pytest.raises(production_docker.DockerExecutionError):lease.execute_agent_process(AgentProcessRequest((checks.PYTHON_PATH,'-c','print(1)')))


@pytest.mark.parametrize('failure',['run','attempt','revoked','deadline','active','final_first'])
def test_host_port_fails_closed_before_process_for_bad_identity_or_authority(failure):
    called=[];clock=[1.0];lease=_lease(clock,lambda *a:called.append(a))
    request=checks.PublicCheckerChallengeRequest('run','attempt','baseline',checks._sha(SOURCE))
    if failure=='run':request=replace(request,run_id='other')
    elif failure=='attempt':request=replace(request,attempt_id='other')
    elif failure=='revoked':lease._grant_state=AttemptGrantState.REVOKING
    elif failure=='deadline':clock[0]=901
    elif failure=='active':lease._active_request_count=1
    else:request=replace(request,stage='final',expected_manifest_sha256='a'*64)
    with pytest.raises(production_docker.DockerExecutionError):lease.execute_public_checker_challenges(request)
    assert called==[]
