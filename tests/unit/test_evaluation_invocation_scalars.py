"""Scalar evidence tests. All Docker responses and private data are synthetic."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys

import pytest

import agent_memory_lab.models.evaluation as models
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.experiment_orchestrator.learning_evaluator_projection import (
    LearningEvaluatorProjectionAdapter, evaluation_scalar_diagnostics_payload,
)
from tests.unit import test_docker_evaluation_control_plane as docker_fixture
from tests.unit import test_learning_evaluator_projection as projection_fixture

COPY = Path(__file__).resolve().parents[2]
# This fails if a frozen live project module slips into the test process.
assert Path(models.__file__).resolve().is_relative_to(COPY / 'src')
assert Path(docker_fixture.__file__).resolve().is_relative_to(COPY / 'tests')

@pytest.fixture(autouse=True)
def deny_real_execution(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError('No real subprocess, Docker, native, or evaluator allowed')
    monkeypatch.setattr(subprocess, 'run', denied)
    monkeypatch.setattr(subprocess, 'Popen', denied)


def project(*, code=5, enabled=True, detail_stdout='SYNTHETIC_PRIVATE_NAME assert SECRET',
            target=models.TestOutcome.FAIL):
    fixture = projection_fixture
    candidate = fixture._candidate()
    request = fixture._request(candidate)
    result = fixture._result(request, target_outcome=target,
        regression_outcome=models.TestOutcome.PASS,
        correctness=(models.TaskCorrectnessVerdict.PASS if target is models.TestOutcome.PASS
                     else models.TaskCorrectnessVerdict.FAIL))
    details = tuple(replace(detail, process_exit_code=(code if i == 0 else 0),
        stdout=detail_stdout, stderr='SYNTHETIC_PRIVATE_TRACE')
        for i, detail in enumerate(result.private_result.details))
    result = replace(result, private_result=replace(result.private_result, details=details))
    clock = iter((21.0,21.25))
    adapter = LearningEvaluatorProjectionAdapter(clock_domain_id='test-monotonic',
        monotonic_clock=lambda: next(clock), include_scalar_diagnostics=enabled)
    evidence=adapter.project(candidate=candidate, request=request, result=result,
        learning_policies=fixture._resolved_learning_policies(),
        expected_semantic_commitment=candidate.semantic_commitment,
        evaluation_timing=fixture._timing(result.phase_evidence_id,10.0,20.0),
        feedback_projection_evidence_id='feedback-projection:attempt-1')
    return evidence

@pytest.mark.parametrize('code,outcome',[(0,models.TestOutcome.PASS),
    (1,models.TestOutcome.FAIL),(2,models.TestOutcome.ERROR),(5,models.TestOutcome.NOT_COLLECTED)])
def test_actual_docker_wait_scalar_does_not_replace_existing_classifier(tmp_path,code,outcome):
    runner=docker_fixture.ScriptedDockerRunner(wait_exit_codes=[code])
    env=DockerExecutionEnvironment(agent_image='unused',evaluator_image='synthetic',
        evaluator=PytestEvaluator(),command_runner=runner,
        monotonic_clock=lambda:runner.clock[0])
    execution=env.run_evaluation_phase(docker_fixture.evaluation_request(tmp_path))
    assert execution.result.private_result.details[0].process_exit_code==code
    assert execution.result.snapshot.observations[0].outcome is outcome
    assert all(args[0]=='docker' for args in runner.calls) # only a fake command runner


def test_known_exit_survives_later_log_failure_without_reclassifying_infrastructure(tmp_path):
    class Runner(docker_fixture.ScriptedDockerRunner):
        def __call__(self,args,timeout):
            if args[1]=='logs':
                self.calls.append(args)
                return subprocess.CompletedProcess(args,1,'','SYNTHETIC logs unavailable')
            return super().__call__(args,timeout)
    runner=Runner(wait_exit_codes=[5])
    env=DockerExecutionEnvironment(agent_image='unused',evaluator_image='synthetic',
        evaluator=PytestEvaluator(),command_runner=runner,monotonic_clock=lambda:runner.clock[0])
    execution=env.run_evaluation_phase(docker_fixture.evaluation_request(tmp_path))
    assert execution.result.private_result.details[0].process_exit_code==5
    assert execution.result.private_result.correctness is models.TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE


def test_timeout_does_not_invent_exit_code(tmp_path):
    runner=docker_fixture.ScriptedDockerRunner(wait_times_out=True,inspect_running=True)
    env=DockerExecutionEnvironment(agent_image='unused',evaluator_image='synthetic',
        evaluator=PytestEvaluator(),command_runner=runner,monotonic_clock=lambda:runner.clock[0])
    execution=env.run_evaluation_phase(docker_fixture.evaluation_request(tmp_path))
    assert execution.result.private_result.details[0].process_exit_code is None
    assert execution.result.snapshot.observations[0].outcome is models.TestOutcome.TIMEOUT

@pytest.mark.parametrize('code',[5,None])
def test_safe_projection_counts_unknown_and_failure_attribution_unchanged(code):
    evidence=project(code=code)
    payload=evaluation_scalar_diagnostics_payload(evidence)
    text=json.dumps(payload,sort_keys=True)
    assert evidence.target_passed is False and evidence.regression_passed is True
    assert evidence.infrastructure_failure is False
    assert payload['failure_attribution_inferred'] is False
    assert payload['verdicts_changed'] is False
    assert len(payload['invocations'])==2
    first=payload['invocations'][0]
    assert first['process_exit_code']==code
    assert first['process_exit_code_status']==('UNKNOWN' if code is None else 'OBSERVED')
    assert first['collected_test_count'] is None and first['executed_test_count'] is None
    assert first['count_witness_status']=='UNKNOWN_NO_TRUSTED_COUNT_INSTRUMENT'
    for prohibited in ('SYNTHETIC','assert','stdout','stderr','invocation_id','test_id','guard_id','selector'):
        assert prohibited not in text


def test_output_prose_cannot_supply_count_witness_or_change_scalars():
    a=project(detail_stdout='collected 999 items; 998 passed; 1 failed')
    b=project(detail_stdout='collected 0 items; no tests ran')
    assert evaluation_scalar_diagnostics_payload(a)==evaluation_scalar_diagnostics_payload(b)


def test_default_adapter_does_not_add_legacy_telemetry():
    evidence=project(enabled=False)
    assert evidence.scalar_diagnostics==()
    assert evaluation_scalar_diagnostics_payload(evidence) is None

@pytest.mark.parametrize('bad',[True,False,'5',5.0])
def test_exit_code_strict_type_rejects_bool_and_coercion(bad):
    with pytest.raises(ValueError):
        models.PrivateTestDetail('synthetic-id','','',process_exit_code=bad)

@pytest.mark.parametrize('count',[0,1,False])
def test_unwitnessed_counts_never_become_zero_or_other_number(count):
    with pytest.raises(ValueError):
        models.EvaluationInvocationScalar(1,None,models.TestExecutionState.COMPLETED,0,
            collected_test_count=count)


def test_swe_and_generic_exit_five_semantics_are_preserved():
    # No real test source or selector is used: synthetic metadata only.
    f=projection_fixture; candidate=f._candidate(); request=f._request(candidate)
    guard=request.authoritative_guards[0]
    assert SWEBenchEvaluator().classify_completed_process(5,'',guard=guard,
        partition=request.invocation_plan.invocations[0].partition) is models.TestOutcome.FAIL
    assert PytestEvaluator().classify_completed_process(5,'',guard=guard) is models.TestOutcome.NOT_COLLECTED


def test_exact_diagnostic_evidence_boundary_rejects_untyped_telemetry():
    with pytest.raises(TypeError):
        evaluation_scalar_diagnostics_payload({'process_exit_code':5})
    with pytest.raises(ValueError):
        replace(project(),scalar_diagnostics=(models.EvaluationInvocationScalar(
            2,None,models.TestExecutionState.COMPLETED,0),))


def test_tampered_scalar_cannot_publish_private_prose_or_fake_counts():
    evidence = project()
    scalar = evidence.scalar_diagnostics[0]
    object.__setattr__(scalar, 'process_exit_code', 'SYNTHETIC_PRIVATE_PROSE')
    with pytest.raises(ValueError):
        evaluation_scalar_diagnostics_payload(evidence)
    with pytest.raises(ValueError):
        scalar.as_dict()
    object.__setattr__(scalar, 'process_exit_code', 5)
    object.__setattr__(scalar, 'executed_test_count', 0)
    with pytest.raises(ValueError):
        evaluation_scalar_diagnostics_payload(evidence)


def test_tampered_diagnostic_tuple_is_revalidated_before_publication():
    evidence = project()
    object.__setattr__(evidence, 'scalar_diagnostics', ({'stdout': 'SYNTHETIC_PRIVATE'},))
    with pytest.raises(ValueError):
        evaluation_scalar_diagnostics_payload(evidence)
