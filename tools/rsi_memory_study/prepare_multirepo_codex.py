"""Provider-free Codex image qualification and fresh original-formal preflight.

Preview is the CLI default. Image qualification is deliberately pre-binding:
it inspects a built, material-pinned overlay and mounts only pristine public
Git candidates for smoke checks. A qualified binding then enables fresh formal
baselines. No native model, auth or reference solution is used by this module.
"""
from __future__ import annotations
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess

from agent_memory_lab.experiment_orchestrator.memory_probe_application import _write_json
from agent_memory_lab.execution.container_image_admission import inspect_and_admit_container_image
from agent_memory_lab.experiment_orchestrator.memory_probe_environment import admit_probe_solver_image
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task
from tools.rsi_memory_study.multirepo_inventory import ROOT, REPO_IDS, SCENARIO_ROOT, repo_spec, validate_repo_spec, verify_repo_files
from tools.rsi_memory_study.run_sequence import canonical, file_sha
from tools.rsi_memory_study.prepare_multirepo import smoke_script
from tools.rsi_memory_study.xarray_environment import owned_probe
from tools.rsi_memory_study.qualify import qualify_task
from tools.rsi_memory_study import codex_multirepo_images as images

PREFLIGHT_SCHEMA = 'rsi-memory-v1.codex-multirepo-environment-preflight/v1'


def _require(value, reason):
    if not value: raise ValueError(reason)


def _inside(path):
    path=Path(path);path=path if path.is_absolute() else ROOT/path
    _require(path.is_relative_to(ROOT) and '..' not in path.parts and not any(p.is_symlink()for p in (path,*path.parents)), 'ordinary repo-owned path required')
    return path


def _output(path):
    path=_inside(path)
    _require(path.is_relative_to(ROOT/'artifacts/rsi-memory-v1') and not path.exists(), 'new owned preparation output required')
    return path


def _ref(path):
    path=_inside(path)
    return {'path':path.relative_to(ROOT).as_posix(),'sha256':file_sha(path)}


def _image_admission(image):
    return {'status':'PASS','image_content_id':image.image_content_id,'platform':image.platform,
        'cli_versions':[[row.cli_id,str(row.executable_path),row.version]for row in image.cli_versions],'provider_called':False}


def _smoke_ok(value,image_id,*,candidate):
    return (value.get('image')==image_id and value.get('network')=='none' and value.get('read_only') is True
        and value.get('candidate_mounted') is candidate and value.get('cleanup_proven') is True
        and type(value.get('exit_code')) is int and value['exit_code']==0 and value.get('result',{}).get('ok') is True)


def _public_candidate(spec,task_id,destination):
    """Materialize only the original local public Git base, without evaluation."""
    validate_repo_spec(spec)
    _require(task_id in spec.task_ids and not destination.exists(), 'fresh finite public candidate required')
    task=load_probe_task(ROOT/SCENARIO_ROOT/spec.scenario_id,task_id)
    source=task.coding_tasks[0].repository_source
    _require(source is not None, 'original public task requires bundled source')
    bundle=_inside(task.bundle_root/source.bundle_path)
    environment={**os.environ,'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':os.devnull,'GIT_TERMINAL_PROMPT':'0'}
    subprocess.run(('git','-c','core.hooksPath=/dev/null','clone','--quiet','--no-checkout','--no-hardlinks',str(bundle),str(destination)),
        env=environment,check=True,capture_output=True,timeout=60)
    subprocess.run(('git','-c','core.hooksPath=/dev/null','-C',str(destination),'checkout','--quiet','--detach',source.revision),
        env=environment,check=True,capture_output=True,timeout=60)
    return destination


def qualify_image(output,spec,*,image_content_id,build_manifest):
    """Build proof -> image admission/smokes -> qualified lock, without a cycle."""
    output=_output(output);inventory=verify_repo_files(spec)
    request=images.prospective_image_admission_request(spec.repo_id,image_content_id=image_content_id,build_manifest=build_manifest,data_root=ROOT)
    output.mkdir(parents=True,exist_ok=False);_write_json(output/'inventory.json',inventory)
    image=inspect_and_admit_container_image(request,docker_client_root=output/'fresh-image-admission')
    _require(image.image_content_id==image_content_id,'fresh overlay admission differs from built image')
    _write_json(output/'image-admission.json',_image_admission(image))
    # Use the finite public package inventory/source-exclusion script.
    script=images.client_inventory_script(spec.repo_id,data_root=ROOT)
    (output/'client-inventory-probe.py').write_text(script)
    probe=owned_probe(image_content_id,script,executable='python3',timeout=90)
    probe['script_sha256']=file_sha(output/'client-inventory-probe.py')
    _write_json(output/'client-inventory-probe.json',probe)
    _require(_smoke_ok(probe,image_content_id,candidate=False),'client inventory/source exclusion probe did not close')
    _write_json(output/'client-inventory.actual.json',probe['result']['client_inventory'])
    smokes=[]
    for task_id in spec.task_ids:
        folder=output/task_id;folder.mkdir()
        candidate=_public_candidate(spec,task_id,folder/'candidate')
        script=smoke_script(spec.repo_id);(folder/'public-smoke.py').write_text(script)
        executable='python3'if spec.repo_id=='pandas'else'python'if spec.repo_id=='xarray'else'python3.9'
        value=owned_probe(image_content_id,script,executable=executable,candidate=candidate,timeout=90,use_entrypoint=spec.repo_id=='xarray')
        _write_json(folder/'public-smoke.json',value)
        _require(_smoke_ok(value,image_content_id,candidate=True),'image task public smoke incomplete; no qualification')
        smokes.append({'task_id':task_id,'evidence':_ref(folder/'public-smoke.json')})
    qualification={'schema':images.QUALIFICATION_SCHEMA,'status':'PASS_PROVIDER_FREE','repo_id':spec.repo_id,
        'image_content_id':image_content_id,'build_manifest':build_manifest,'image_admission':_ref(output/'image-admission.json'),
        'client_inventory':_ref(output/'client-inventory.actual.json'),'public_smokes':smokes,
        'provider_called':False,'native_model_qualification_inherited':False}
    # Source exclusion belongs to the exact finite image qualification schema.
    qualification.update(images.image_source_exclusion_fields(_ref(output/'client-inventory-probe.json')))
    _write_json(output/'image-qualification.json',qualification)
    payload=images.qualified_lock_payload(spec.repo_id,image_content_id=image_content_id,build_manifest=build_manifest,
        qualification_manifest=_ref(output/'image-qualification.json'),data_root=ROOT)
    _write_json(output/'solver-image.lock.json',payload)
    binding=images.read_image_binding(output/'solver-image.lock.json',data_root=ROOT)
    images.validate_image_binding(binding,repo_spec=spec,require_qualified=True)
    return binding


def prepare_repo(output,spec,binding):
    output=_output(output);images.validate_image_binding(binding,repo_spec=spec,require_qualified=True)
    inventory=verify_repo_files(spec)
    output.mkdir(parents=True,exist_ok=False);_write_json(output/'inventory.json',inventory)
    image=inspect_and_admit_container_image(images.codex_sequence_image_admission_request(ROOT/binding.solver_lock_path,data_root=ROOT),
        docker_client_root=output/'fresh-agent-admission')
    images.require_admitted_codex_image(image,binding=binding,repo_spec=spec)
    _write_json(output/'agent-admission.json',_image_admission(image))
    builder=None
    if spec.catalog_mode=='task-environment':
        from tools.rsi_memory_study.task_environment import verify_task_environment,_build_catalog
        from tools.rsi_memory_study.codex_multirepo_environment import parent_environment_pin
        proof=verify_task_environment(ROOT,parent_environment_pin(spec),expected_scenario_id=spec.scenario_id,expected_task_ids=spec.task_ids)
        formal=admit_probe_solver_image(output/'fresh-formal-parent-admission',lock_path=ROOT/spec.solver_lock_path)
        _require(formal.image_content_id==spec.image_content_id==binding.parent_solver_image_content_id==proof['image_content_id'], 'original Xarray formal image changed')
        _write_json(output/'formal-parent-admission.json',_image_admission(formal));_write_json(output/'parent-task-environment.json',proof)
        builder=lambda catalog,original_id,projection:_build_catalog(catalog,original_id,projection,proof['core'],formal)
    results=[]
    for task_id in spec.task_ids:
        folder=output/task_id
        baseline=qualify_task(spec.scenario_id,task_id,folder,scenario_root=ROOT/SCENARIO_ROOT/spec.scenario_id,
            catalog_builder=builder,reference_smoke=False,evaluation_timeout_seconds=180)
        script=smoke_script(spec.repo_id);(folder/'public-import-smoke.py').write_text(script)
        executable='python3'if spec.repo_id=='pandas'else'python'if spec.repo_id=='xarray'else'python3.9'
        smoke=owned_probe(binding.image_content_id,script,executable=executable,candidate=folder/'candidate',timeout=90,use_entrypoint=spec.repo_id=='xarray')
        smoke.update(agent_image_content_id=binding.image_content_id,formal_evaluator_policy='original_canonical_catalog_or_original_Xarray_parent')
        _write_json(folder/'public-import-smoke.json',smoke)
        ok=(baseline.get('status')=='completed' and baseline.get('owned_cleanup_proven') is True and _smoke_ok(smoke,binding.image_content_id,candidate=True))
        results.append({'repo':spec.repo_id,'task_id':task_id,'ready':ok,
            'initial_target':baseline.get('partition_statuses',{}).get('target'),'initial_regression':baseline.get('partition_statuses',{}).get('regression'),
            'baseline_result':_ref(folder/'result.json'),'solver_smoke':_ref(folder/'public-import-smoke.json')})
        _write_json(output/'results.json',{'repo_spec':spec.metadata(),'codex_image_binding':binding.metadata(),'tasks':results})
        if not ok:
            _write_json(output/'closure.json',{'schema':PREFLIGHT_SCHEMA,'status':'ENVIRONMENT_NOT_READY','repo':spec.repo_id,
                'planned_tasks':len(spec.task_ids),'checked_tasks':len(results),'provider_called':False,'reference_loaded':False})
            raise ValueError('fresh Codex initial evaluator/overlay smoke failed; do not admit native cells')
    result={'schema':PREFLIGHT_SCHEMA,'status':'READY','repo':spec.repo_id,'planned_tasks':len(spec.task_ids),'checked_tasks':len(results),
        'provider_called':False,'reference_loaded':False,'codex_image_binding_sha256':canonical(binding.metadata()),
        'results_sha256':file_sha(output/'results.json'),'inventory_sha256':file_sha(output/'inventory.json'),
        'scope':'Fresh original formal baselines and qualified Codex agent-overlay public smokes; no native model or memory-effect evidence'}
    _write_json(output/'closure.json',result)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('mode',choices=('image-qualify','preflight'))
    parser.add_argument('repo',choices=REPO_IDS);parser.add_argument('output',type=Path)
    parser.add_argument('--image-content-id');parser.add_argument('--build-manifest',type=Path)
    parser.add_argument('--image-binding-lock',type=Path);parser.add_argument('--run',action='store_true')
    args=parser.parse_args();spec=repo_spec(args.repo);output=_output(args.output)
    if args.mode=='image-qualify':
        _require(args.build_manifest is not None and args.image_content_id is not None,'explicit actual build manifest/image identity required')
        build=_ref(args.build_manifest)
        images.prospective_image_admission_request(spec.repo_id,image_content_id=args.image_content_id,build_manifest=build,data_root=ROOT)
        if args.run:result=qualify_image(output,spec,image_content_id=args.image_content_id,build_manifest=build).metadata()
        else:result={'status':'PREVIEW_ZERO_WRITES_ZERO_PROCESSES','phase':'pre_binding_provider_free_image_qualification'}
    else:
        _require(args.image_binding_lock is not None,'exact qualified Codex overlay lock required')
        binding=images.read_image_binding(args.image_binding_lock,data_root=ROOT);images.validate_image_binding(binding,repo_spec=spec,require_qualified=True)
        if args.run:result=prepare_repo(output,spec,binding)
        else:result={'status':'PREVIEW_ZERO_WRITES_ZERO_PROCESSES','phase':'fresh_original_formal_and_overlay_preflight'}
    print(json.dumps(result,sort_keys=True))


if __name__=='__main__':main()
