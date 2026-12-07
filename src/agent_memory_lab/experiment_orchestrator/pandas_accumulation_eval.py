"""Offline baseline qualification for the remaining public Pandas tasks."""
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import subprocess
import time
import yaml
from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeEpisode, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import probe_policies, project_probe_catalog
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task, probe_task_content_sha256
from agent_memory_lab.experiment_orchestrator.memory_probe_study import canonical_hash
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment, RepositoryRevisionEvaluatorBinding, EvaluatorResourceProfile, _subprocess_runner
from agent_memory_lab.models.evaluation import EvaluationPhase, EvaluationPhaseRequest, EvaluationInvocationPlan, EvaluationPartition, EvaluatorSemanticDescriptor, derive_evaluation_partition_verdicts, validate_evaluation_result_for_request
ROOT = Path(__file__).resolve().parents[3]
SCENARIO = 'featurebench-pandas-large-3'
SCENARIO_ROOT = ROOT/'benchmarks/coding_agent_memory_continuity/repository_scenarios'/SCENARIO
OUT = ROOT/'artifacts/pandas-accumulation-v2'
TASKS = ('large-test-describe','large-test-info')

def write_new(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x') as f: json.dump(value,f,indent=2,default=str);f.write('\n')

def evaluate(scenario, candidate, run_id, *, guards=None, invocations=None):
    guards = guards or scenario.guards_for_task(1)
    invocations = invocations or scenario.learning_evaluation_invocation_plan_for_task(1)
    task = ProbeTask(SCENARIO,scenario.coding_tasks[0].coding_task_id)
    plan=ProbePlan('pandas-accumulation-eval',(ProbeEpisode('eval',ProbeTask(SCENARIO,'large-test-all-methods'),task),),arms=('none',))
    policies,_=probe_policies(plan,True,invocations.required_invocation_count)
    catalog=yaml.safe_load((ROOT/'benchmarks/coding_agent_memory_continuity/suites/long-v1/evaluator-catalog.yaml').read_text())
    route=next(r for r in catalog['bindings'] if r['binding_id']=='pandas311')
    assert scenario.coding_tasks[0].repository_source.revision in route['repository_revisions']
    creates=[]
    def runner(args,timeout):
        if args[1]=='create':
            assert args[args.index('--network')+1]=='none';creates.append(True)
        return _subprocess_runner(args,timeout)
    env= DockerExecutionEnvironment(agent_image=route['image_reference'],evaluator_bindings=(RepositoryRevisionEvaluatorBinding(
        repository_revision=scenario.coding_tasks[0].repository_source.revision,evaluator_image=route['image_reference'],evaluator=SWEBenchEvaluator(),resources=EvaluatorResourceProfile(**route['resources'])),),command_runner=runner,production_run_id=run_id)
    request=EvaluationPhaseRequest(snapshot_id=run_id,phase=EvaluationPhase.ATTEMPT,task_position=1,attempt_number=1,
        candidate_snapshot=candidate,scenario_bundle_root=scenario.bundle_root,authoritative_guards=guards,invocation_plan=invocations,
        policy_resolution_id=run_id+':policy',policies=policies,candidate_python_path=scenario.candidate_python_path,
        repository_source=scenario.coding_tasks[0].repository_source,evaluator_semantic_descriptor=EvaluatorSemanticDescriptor(
            evaluator_id=catalog['evaluator']['evaluator_id'],evaluator_runtime_sha256=route['image_content_id'].removeprefix('sha256:'),evaluator_configuration_sha256=catalog['evaluator']['configuration_sha256']))
    before=candidate_tree_sha256(candidate);start=time.monotonic();execution=env.run_evaluation_phase(request)
    validate_evaluation_result_for_request(execution.result,request)
    verdicts={v.partition.value:v.status.value for v in derive_evaluation_partition_verdicts(execution.result.private_result.snapshot.observations)}
    result={'partition_statuses':verdicts,'target_passed':verdicts.get('target')=='pass','regression_passed':verdicts.get('regression')=='pass',
        'infrastructure_failure_reason':execution.result.infrastructure_failure_reason,'guard_assets_verified':execution.result.guard_assets_verified,
        'evaluator_containers_removed':execution.result.evaluator_containers_removed,'evaluator_quiescent':env.learning_evaluation_quiescent,
        'snapshot_sha256':before,'snapshot_unchanged':before==candidate_tree_sha256(candidate),'network_none':all(creates),'elapsed_seconds':time.monotonic()-start,
        'provider_called':False,'private_test_output_persisted':False}
    assert result['infrastructure_failure_reason'] is None and all(result[k] for k in ['guard_assets_verified','evaluator_containers_removed','evaluator_quiescent','snapshot_unchanged','network_none'])
    return result

def qualify():
    for task in TASKS:
        folder=OUT/'preflight'/task
        if (folder/'result.json').exists(): continue
        folder.mkdir(exist_ok=True)
        scenario=load_probe_task(SCENARIO_ROOT,task);source=scenario.coding_tasks[0].repository_source
        candidate=folder/'candidate'
        if not candidate.exists(): subprocess.run(['git','clone','--quiet','--no-checkout',str(SCENARIO_ROOT/source.bundle_path),str(candidate)],check=True)
        subprocess.run(['git','-C',str(candidate),'checkout','--quiet',source.revision],check=True)
        guard=scenario.guards_for_task(1)[0];full=scenario.learning_evaluation_invocation_plan_for_task(1)
        inv=next(i for i in full.invocations if i.partition is EvaluationPartition.REGRESSION)
        only=EvaluationInvocationPlan(invocations=(replace(inv,order=1),),required_partitions=frozenset({guard.visibility}))
        rows=[]
        for n,selector in enumerate(guard.repository_test.pass_to_pass):
            g=replace(guard,repository_test=replace(guard.repository_test,pass_to_pass=(selector,)))
            saved=folder/f'selector-{n}.json'
            result=json.loads(saved.read_text()) if saved.exists() else evaluate(scenario,candidate,f'pandas-acc-baseline-{task}-{n}',guards=(g,),invocations=only)
            rows.append({'selector':selector,**result});print(json.dumps({'task':task,'selector':selector,'passed':result['regression_passed']}),flush=True)
            if not saved.exists(): write_new(saved,rows[-1])
        passing=[r['selector'] for r in rows if r['regression_passed']]
        chosen=passing or list(guard.repository_test.pass_to_pass)
        g=replace(guard,repository_test=replace(guard.repository_test,pass_to_pass=tuple(chosen)))
        result=evaluate(scenario,candidate,f'pandas-acc-baseline-{task}-qualified',guards=(g,))
        assert not result['target_passed'] and (result['regression_passed'] or not passing)
        write_new(folder/'result.json',{'task':task,'revision':source.revision,'upstream_revision':source.upstream_revision,
            'original_projection_sha256':probe_task_content_sha256(scenario),'regression_selectors':chosen,'baseline_passing_regression_selectors':passing,'regression_risk_identifiable':bool(passing),'excluded_baseline_failures':[r['selector'] for r in rows if not r['regression_passed']],
            'selection_rule':'unchanged baseline only; before solver candidates','rows':rows,**result})

def load_task(scenario_root,task):
    assert task in TASKS
    baseline=json.loads((OUT/'preflight'/task/'result.json').read_text())
    scenario=load_probe_task(scenario_root,task)
    assert probe_task_content_sha256(scenario)==baseline['original_projection_sha256']
    guard=scenario.authoritative_guards[0]
    projected=replace(scenario,authoritative_guards=(replace(guard,repository_test=replace(guard.repository_test,pass_to_pass=tuple(baseline['regression_selectors']))),))
    return replace(projected,source_revision='memory-probe-v1:sha256:'+probe_task_content_sha256(projected))

if __name__=='__main__':qualify()
