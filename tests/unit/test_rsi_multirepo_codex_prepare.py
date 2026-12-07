"""Fake producer-chain execution: built image -> binding -> fresh preflight."""
from pathlib import Path,PurePosixPath
from dataclasses import dataclass
from types import SimpleNamespace
import json
import pytest
from tools.rsi_memory_study import prepare_multirepo_codex as p,run_multirepo_codex as runner,codex_multirepo_images as images
from tools.rsi_memory_study.multirepo_inventory import repo_spec
from test_rsi_multirepo_codex_runner import binding

STAGING=Path(__file__).resolve().parents[2]
assert Path(p.__file__).is_relative_to(STAGING)


def image(spec):
    b=binding(spec)
    return SimpleNamespace(image_content_id=b.image_content_id,platform='linux/arm64',
        cli_versions=[SimpleNamespace(cli_id=kind,executable_path=PurePosixPath(path),version=version)for kind,path,version in images.CLI_VERSIONS])


def smoke(image_id,*,candidate):
    return {'image':image_id,'network':'none','read_only':True,'candidate_mounted':candidate,'cleanup_proven':True,
        'exit_code':0,'result':{'ok':True,'client_inventory':{'entries':[],'global_codex':{}},'source_exclusion':{'ok':True}}}


def setup(tmp_path,monkeypatch,repo='sympy'):
    monkeypatch.setattr(p,'ROOT',tmp_path);monkeypatch.setattr(runner,'ROOT',tmp_path)
    spec=repo_spec(repo);b=binding(spec);inventory={'repo_spec':spec.metadata()}
    monkeypatch.setattr(p,'verify_repo_files',lambda spec:inventory)
    output=tmp_path/'artifacts/rsi-memory-v1/preparation'
    return spec,b,inventory,output


@pytest.mark.parametrize('failure',[None,'build','inventory','tasksmoke'])
def test_pre_binding_image_producer_has_no_circular_qualified_dependency(tmp_path,monkeypatch,failure):
    spec,b,inventory,output=setup(tmp_path,monkeypatch);events=[];state={'qualified':False}
    def prospective(repo,**kw):
        events.append('prospective')
        if failure=='build':raise ValueError('not actually built')
        return object()
    monkeypatch.setattr(images,'prospective_image_admission_request',prospective,raising=False)
    def admitted(*a,**kw):events.append('fresh-admit');return image(spec)
    monkeypatch.setattr(p,'inspect_and_admit_container_image',admitted)
    monkeypatch.setattr(images,'client_inventory_script',lambda *a,**kw:'fake bounded public inventory probe',raising=False)
    monkeypatch.setattr(images,'image_source_exclusion_fields',lambda ref:{'source_exclusion':ref},raising=False)
    def probe(image_id,script,**kw):
        events.append('task-smoke'if kw.get('candidate')else'inventory-probe')
        result=smoke(image_id,candidate=kw.get('candidate')is not None)
        if failure=='inventory'and not kw.get('candidate')or failure=='tasksmoke'and kw.get('candidate'):result['cleanup_proven']=False
        return result
    monkeypatch.setattr(p,'owned_probe',probe)
    def candidate(spec,task,path):path.mkdir();return path
    monkeypatch.setattr(p,'_public_candidate',candidate)
    def payload(repo,**kw):
        events.append('qualified-lock')
        assert not state['qualified'] and events.count('task-smoke')==len(spec.task_ids)
        assert (output/'image-admission.json').is_file()and(output/'client-inventory.actual.json').is_file()
        assert json.loads((output/'client-inventory-probe.json').read_text())['script_sha256']==p.file_sha(output/'client-inventory-probe.py')
        state['qualified']=True;return {'fake_material_proof':True}
    monkeypatch.setattr(images,'qualified_lock_payload',payload)
    def read(*a,**kw):
        events.append('read-qualified');assert state['qualified']and(output/'solver-image.lock.json').is_file();return b
    monkeypatch.setattr(images,'read_image_binding',read)
    monkeypatch.setattr(images,'validate_image_binding',lambda value,**kw:value if state['qualified']else pytest.fail('binding required before image proof'))
    if failure:
        with pytest.raises(ValueError):p.qualify_image(output,spec,image_content_id=b.image_content_id,build_manifest={'path':'build.json','sha256':'a'*64})
        assert not (output/'solver-image.lock.json').exists()and not state['qualified']
        if failure=='build':assert not output.exists()
    else:
        assert p.qualify_image(output,spec,image_content_id=b.image_content_id,build_manifest={'path':'build.json','sha256':'a'*64})==b
        assert events[:3]==['prospective','fresh-admit','inventory-probe']and events[-2:]==['qualified-lock','read-qualified']


@pytest.mark.parametrize('repo',['pandas','xarray'])
def test_fresh_preflight_keeps_pristine_regression_fail_and_original_formal_image(tmp_path,monkeypatch,repo):
    spec,b,inventory,output=setup(tmp_path,monkeypatch,repo);observed=[]
    monkeypatch.setattr(images,'validate_image_binding',lambda value,**kw:value)
    monkeypatch.setattr(images,'codex_sequence_image_admission_request',lambda *a,**kw:object())
    monkeypatch.setattr(images,'require_admitted_codex_image',lambda value,**kw:b)
    monkeypatch.setattr(p,'inspect_and_admit_container_image',lambda *a,**kw:image(spec))
    monkeypatch.setattr(p,'owned_probe',lambda image_id,script,**kw:smoke(image_id,candidate=True))
    if repo=='xarray':
        from tools.rsi_memory_study import task_environment
        proof={'image_content_id':spec.image_content_id,'core':{'resources':{'old':'same'}}}
        monkeypatch.setattr(task_environment,'verify_task_environment',lambda *a,**kw:proof)
        monkeypatch.setattr(task_environment,'_build_catalog',lambda catalog,original_id,projection,core,formal:observed.append(formal.image_content_id))
        formal=image(spec);formal.image_content_id=spec.image_content_id
        monkeypatch.setattr(p,'admit_probe_solver_image',lambda *a,**kw:formal)
    def baseline(scenario,task,folder,**kw):
        assert kw['reference_smoke']is False and kw['evaluation_timeout_seconds']==180
        if kw['catalog_builder']:kw['catalog_builder'](None,scenario,None)
        folder.mkdir();(folder/'candidate').mkdir()
        result={'status':'completed','owned_cleanup_proven':True,'partition_statuses':{'target':'pass','regression':'fail'}}
        (folder/'result.json').write_text(json.dumps(result));return result
    monkeypatch.setattr(p,'qualify_task',baseline)
    result=p.prepare_repo(output,spec,b)
    assert result['status']=='READY'and result['checked_tasks']==len(spec.task_ids)
    admitted,tasks=runner.require_preflight(output/'closure.json',spec,inventory,b)
    assert all(task['initial_regression']=='fail'for task in tasks)
    if repo=='xarray':assert observed==[spec.image_content_id]*len(spec.task_ids)and spec.image_content_id!=b.image_content_id


def test_unqualified_full_preflight_refuses_before_any_inspector(tmp_path,monkeypatch):
    spec,b,inventory,output=setup(tmp_path,monkeypatch)
    monkeypatch.setattr(p,'inspect_and_admit_container_image',lambda *a,**kw:pytest.fail('must not inspect'))
    with pytest.raises(ValueError):p.prepare_repo(output,spec,None)
    assert not output.exists()


# The image-helper fixture copies only six explicit public image/client metadata
# pins into a temporary root; it contains no task/candidate/private data.
from test_rsi_codex_multirepo_images import metadata_root,image_fixture


@pytest.mark.parametrize('repo',['sympy','pandas'])
def test_real_finite_image_helper_accepts_producer_without_preexisting_binding(metadata_root,monkeypatch,repo):
    root=metadata_root;spec=repo_spec(repo)
    old_path,old_lock,build,qual=image_fixture(root,repo)
    raw_probe=json.loads((root/qual['source_exclusion']['path']).read_text())
    # Remove only this unit fixture's old qualification/lock. The actual image
    # producer must begin with build proof, not an already qualified binding.
    old_path.unlink();(root/old_lock['qualification_manifest']['path']).unlink()
    monkeypatch.setattr(p,'ROOT',root);monkeypatch.setattr(p,'verify_repo_files',lambda spec:{'repo_spec':spec.metadata()})
    fake_image=image(spec);fake_image.image_content_id=old_lock['image_content_id']
    monkeypatch.setattr(p,'inspect_and_admit_container_image',lambda *a,**kw:fake_image)
    # Keep all of images' real material/schema/source-exclusion readers. Only
    # Docker-facing admission and container execution are replaced by fakes.
    @dataclass
    class CLI:
        cli_id:str
        executable_path:PurePosixPath
        version:str
    @dataclass
    class Request:
        image_reference:str
        expected_platform:str
        expected_cli_versions:tuple
    def parent_request(path):
        return Request(image_reference='agent-memory-lab-memory-probe-solver@'+spec.image_content_id,
            expected_platform='linux/arm64',expected_cli_versions=tuple(CLI(kind,PurePosixPath(path),'codex-cli 0.144.1'if kind=='codex'else version)for kind,path,version in images.CLI_VERSIONS))
    monkeypatch.setattr(images,'_parent_admission_request',parent_request)
    def materialize(spec,task,path):path.mkdir();return path
    monkeypatch.setattr(p,'_public_candidate',materialize)
    def probe(image_id,script,**kw):
        if kw.get('candidate')is None:return json.loads(json.dumps(raw_probe))
        return smoke(image_id,candidate=True)
    monkeypatch.setattr(p,'owned_probe',probe)
    output=root/'artifacts/rsi-memory-v1/new-image-proof'
    binding=p.qualify_image(output,spec,image_content_id=old_lock['image_content_id'],build_manifest=old_lock['build_manifest'])
    assert images.validate_image_binding(binding,repo_spec=spec) is binding
    assert binding.solver_lock_path==str((output/'solver-image.lock.json').relative_to(root))
    assert binding.metadata()['native_model_qualification_inherited']is False
