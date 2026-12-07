"""Fake metadata proves distinct Codex-agent/original-formal image identities."""
from dataclasses import dataclass
from pathlib import Path
import json
from types import SimpleNamespace
import pytest
from tools.rsi_memory_study import codex_multirepo_environment as e,codex_multirepo_images as images

STAGING=Path(__file__).resolve().parents[2]
assert Path(e.__file__).is_relative_to(STAGING)


def write(path,value):path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value))


def fixture(tmp_path,monkeypatch):
    monkeypatch.setattr(e,'ROOT',tmp_path);monkeypatch.setattr(e,'validate_repo_spec',lambda spec:spec)
    monkeypatch.setattr(images,'validate_image_binding',lambda binding,**kw:binding)
    manifest=tmp_path/'public-metadata/parent-environment.json';write(manifest,{'resources':{'memory_limit_bytes':1000,'cpu_limit':1}})
    parent_lock=tmp_path/'parent.lock.json';write(parent_lock,{'image_content_id':'sha256:'+'1'*64})
    overlay_lock=tmp_path/'overlay.lock.json';write(overlay_lock,{'image_content_id':'sha256:'+'2'*64})
    spec=SimpleNamespace(repo_id='xarray',catalog_mode='task-environment',task_ids=('exp-1','rel-2'),
        image_content_id='sha256:'+'1'*64,task_environment_manifest_path='public-metadata/parent-environment.json',
        task_environment_manifest_sha256=e.file_sha(manifest),solver_lock_sha256=e.file_sha(parent_lock),metadata=lambda:{'repo_id':'xarray','tasks':['exp-1','rel-2']})
    binding=images.CodexImageBinding('xarray','sha256:'+'2'*64,'overlay.lock.json',e.file_sha(overlay_lock),spec.image_content_id,spec.solver_lock_sha256,'build.json','a'*64,'qual.json','b'*64,tmp_path)
    config={'task_environment':e.parent_environment_pin(spec),'codex_environment_mode':e.MODE,'codex_image_binding':binding.metadata()}
    observation=lambda image:{'image_content_id':image,'platform':'linux/arm64','trusted_admission_evidence_sha256':'c'*64,'python_version':'3.11.9','dependency_versions':[{'name':'pytest','version':'8'}]}
    record={'schema':e.SCHEMA,'mode':e.MODE,'repo_spec':spec.metadata(),'codex_image_binding':binding.metadata(),
        'config_sha256':e.canonical(config),'parent_environment':e.parent_environment_pin(spec),'formal_image_unchanged':True,
        'separate_image_admissions':True,'formal_catalog_uses_parent_image':True,'task_ids':list(spec.task_ids),'network_none':True,
        'formal_image':observation(spec.image_content_id),'agent_image':observation(binding.image_content_id),'resources':{'memory_limit_bytes':1000,'cpu_limit':1}}
    output=tmp_path/'output';write(output/'codex-task-environment-admission.json',record)
    archive=output/'codex-task-environment';archive.mkdir()
    for name,path in [('parent-environment.json',manifest),('parent-solver.lock.json',parent_lock),('codex-solver.lock.json',overlay_lock)]: (archive/name).write_bytes(path.read_bytes())
    return output,config,spec,binding,record


@pytest.mark.parametrize('damage',[None,'formaloverlay','agentparent','sameobjectidentity','resources','network','deps','archive','missingfresh','missingtask'])
def test_two_image_adapter_does_not_change_formal_semantics_or_relax_evidence(tmp_path,monkeypatch,damage):
    output,config,spec,binding,record=fixture(tmp_path,monkeypatch)
    if damage=='formaloverlay':record['formal_image']['image_content_id']=binding.image_content_id
    if damage=='agentparent':record['agent_image']['image_content_id']=spec.image_content_id
    if damage=='sameobjectidentity':record['separate_image_admissions']=False
    if damage=='resources':record['resources']['memory_limit_bytes']=2000
    if damage=='network':record['network_none']=False
    if damage=='deps':record['agent_image']['dependency_versions']=[]
    if damage=='archive':(output/'codex-task-environment/codex-solver.lock.json').write_text('{}')
    if damage=='missingfresh':record['agent_image'].pop('trusted_admission_evidence_sha256')
    if damage=='missingtask':record['task_ids'].pop()
    write(output/'codex-task-environment-admission.json',record)
    if damage is None:assert e.verify_codex_environment_record(output,config,spec,binding)==record
    else:
        with pytest.raises(ValueError):e.verify_codex_environment_record(output,config,spec,binding)


def test_unqualified_adapter_cannot_load_runtime_or_admit_images(tmp_path,monkeypatch):
    from tools.rsi_memory_study.multirepo_inventory import repo_spec
    from tools.rsi_memory_study import task_environment
    monkeypatch.setattr(task_environment,'verify_task_environment',lambda *a,**kw:pytest.fail('must refuse before runtime lookup'))
    with pytest.raises(ValueError):e.bind_codex_environment(object(),tmp_path,{},repo_spec('xarray'),None)
    assert list(tmp_path.iterdir())==[]
