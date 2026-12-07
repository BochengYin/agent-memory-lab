"""Provider-free new-five image preparation and natural baseline preflight.

Legacy preparation routes are deliberately unchanged. Every formal evaluation
uses the admitted canonical parent; only the Codex agent public smoke uses the
qualified binary overlay. No solver, provider, auth or reference is invoked.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import uuid

from tools.rsi_memory_study.five_repo_environments import (
    ROOT, command, docker, file_pin, inspect_image, opaque_grader_streams,
    public_smoke_script, sha, write_json,
)


def _require(value, message):
    if not value:
        raise ValueError(message)


def _new_output(output):
    output = Path(output).absolute()
    _require(".." not in output.parts and output.is_relative_to(ROOT / "artifacts/rsi-memory-v1") and not output.exists()
             and not any(p.is_symlink() for p in (output, *output.parents)), "fresh owned artifact output required")
    output.mkdir(parents=True)
    return output


def _inspection(image_id):
    observed = inspect_image(image_id)
    config = observed["Config"]
    return {"image_content_id": image_id, "platform": observed["Os"] + "/" + observed["Architecture"],
            "user": config["User"], "working_dir": config["WorkingDir"],
            "entrypoint": config.get("Entrypoint"), "cmd": config.get("Cmd"),
            "env": config["Env"], "rootfs_layers": observed["RootFS"]["Layers"]}


def _smoke_script(repo_id):
    return public_smoke_script(repo_id).replace("print(json.dumps(out,sort_keys=True))",
        "out['ok']=out.get('status')=='passed'\nprint(json.dumps(out,sort_keys=True))")


def _smoke_valid(smoke, image_id, expected):
    actual = smoke.get("result", {})
    return (smoke.get("image") == image_id and smoke.get("network") == "none"
        and smoke.get("candidate_mounted") is smoke.get("read_only") is smoke.get("cleanup_proven") is True
        and type(smoke.get("exit_code")) is int and smoke["exit_code"] == 0 and actual.get("ok") is True
        and actual.get("actual_python_version") == expected["python_version"]
        and actual.get("actual_executable") == expected["executable"])


def _scopes(core, image_id):
    from agent_memory_lab.execution.new_five_native_build import scope_from_core as native
    from agent_memory_lab.execution.new_five_public_links import scope_from_core as links
    from agent_memory_lab.execution.new_five_pytest_cache import scope_from_core as cache
    return {"new_five_native_build_scope": native(core, formal_image_content_id=image_id),
            "public_repository_link_scope": links(core),
            "pytest_cache_execution_scope": cache(core, formal_image_content_id=image_id)}


def build_codex_overlay(spec, output):
    """Build and actually qualify the finite pinned Codex client overlay."""
    from agent_memory_lab.execution.container_image_admission import inspect_and_admit_container_image
    from tools.rsi_memory_study import codex_multirepo_images as images
    from tools.rsi_memory_study.prepare_multirepo_codex import _image_admission, _public_candidate
    from tools.rsi_memory_study.task_environment import verify_task_environment
    from tools.rsi_memory_study.xarray_environment import owned_probe
    output = _new_output(output)
    plan = images.overlay_build_plan(spec.repo_id, data_root=ROOT)
    context = output / "context"
    context.mkdir()
    for name, body in plan["context_files"].items():
        (context / name).write_text(body)
    alias = "agent-memory-lab-new-five:overlay-parent-" + uuid.uuid4().hex
    source_alias = "agent-memory-lab-new-five:overlay-client-" + uuid.uuid4().hex
    source_image = plan.get("source_client_image_content_id")
    source_argument = plan.get("source_client_image_build_arg")
    _require(source_image == images.SOURCE_IMAGE_ID and source_argument == "CODEX_CLIENT_IMAGE",
             "exact pinned new-five client image build input required")
    _require(inspect_image(source_image).get("Id") == source_image,
             "local source client image differs from its immutable config identity")
    _require(inspect_image(spec.image_content_id).get("Id") == spec.image_content_id,
             "local solver parent image differs from its immutable config identity")
    tag = "agent-memory-lab-codex01591-probe-solver:new-five-" + spec.repo_id + "-" + uuid.uuid4().hex
    temporary = []
    try:
        for identity, temporary_tag in ((spec.image_content_id, alias), (source_image, source_alias)):
            docker("tag", identity, temporary_tag)
            temporary.append((temporary_tag, identity))
            _require(docker("image", "inspect", "--format", "{{.Id}}", temporary_tag) == identity,
                     "temporary build tag differs from its exact local image")
        write_json(output / "build-image-bindings.json", {
            "parent_image_content_id": spec.image_content_id, "source_client_image_content_id": source_image,
            "parent_temporary_tag": alias, "source_client_temporary_tag": source_alias,
            "source_client_build_argument": source_argument, "provider_called": False})
        built = command(("docker", "build", "--network=none", "--pull=false", "--platform=linux/arm64",
            "--build-arg", "SOLVER_PARENT_IMAGE=" + alias,
            "--build-arg", source_argument + "=" + source_alias, "--tag", tag, str(context)), timeout=600)
    finally:
        cleanup_errors = []
        for temporary_tag, identity in reversed(temporary):
            try:
                _require(docker("image", "inspect", "--format", "{{.Id}}", temporary_tag) == identity,
                         "temporary build tag changed; unrelated image cleanup refused")
                docker("image", "rm", temporary_tag)
            except Exception as error:
                cleanup_errors.append(error)
        if cleanup_errors:
            raise cleanup_errors[0]
    (output / "build.stdout").write_text(built.stdout)
    (output / "build.stderr").write_text(built.stderr)
    _require(built.returncode == 0, "new-five public binary overlay build failed; raw build logs retained")
    image_id = docker("image", "inspect", "--format", "{{.Id}}", tag)
    for name, value in (("parent-inspection", _inspection(spec.image_content_id)),
                        ("overlay-inspection", _inspection(image_id))):
        write_json(output / (name + ".json"), value)
    manifest = {"schema": images.BUILD_SCHEMA, "status": "BUILT_PROVIDER_FREE", "repo_id": spec.repo_id,
        "image_content_id": image_id, "parent_solver_lock": plan["parent_solver_lock"],
        "source_client_lock": plan["source_client_lock"], "context_file_sha256s": plan["context_file_sha256s"],
        "parent_inspection": file_pin(output / "parent-inspection.json"),
        "overlay_inspection": file_pin(output / "overlay-inspection.json"),
        "provider_called": False, "native_model_qualification_inherited": False}
    write_json(output / "build-manifest.json", manifest)
    build_pin = file_pin(output / "build-manifest.json")
    request = images.prospective_image_admission_request(spec.repo_id, image_content_id=image_id,
        build_manifest=build_pin, data_root=ROOT)
    admitted = inspect_and_admit_container_image(request, docker_client_root=output / "image-admission")
    write_json(output / "image-admission.json", _image_admission(admitted))
    script = images.client_inventory_script(spec.repo_id, data_root=ROOT)
    (output / "client-inventory-probe.py").write_text(script)
    probe = owned_probe(image_id, script, executable="python3", timeout=90)
    probe["script_sha256"] = sha(script.encode())
    write_json(output / "client-inventory-probe.json", probe)
    _require(probe.get("exit_code") == 0 and probe.get("cleanup_proven") is True
        and probe.get("result", {}).get("ok") is True, "actual client bytes/source-exclusion probe failed")
    write_json(output / "client-inventory.actual.json", probe["result"]["client_inventory"])
    proof = verify_task_environment(ROOT, {"path": spec.task_environment_manifest_path,
        "sha256": spec.task_environment_manifest_sha256}, expected_scenario_id=spec.scenario_id)
    smokes = []
    for task_id in spec.task_ids:
        folder = output / task_id
        folder.mkdir()
        candidate = _public_candidate(spec, task_id, folder / "candidate")
        script = _smoke_script(spec.repo_id)
        (folder / "public-smoke.py").write_text(script)
        smoke = owned_probe(image_id, script, executable="python", candidate=candidate, timeout=90)
        write_json(folder / "public-smoke.json", smoke)
        _require(_smoke_valid(smoke, image_id, proof["core"]["task_interpreters"][task_id]),
                 "actual Codex overlay candidate/interpreter/API smoke failed")
        smokes.append({"task_id": task_id, "evidence": file_pin(folder / "public-smoke.json")})
    qualification = {"schema": images.QUALIFICATION_SCHEMA, "status": "PASS_PROVIDER_FREE", "repo_id": spec.repo_id,
        "image_content_id": image_id, "build_manifest": build_pin,
        "image_admission": file_pin(output / "image-admission.json"),
        "client_inventory": file_pin(output / "client-inventory.actual.json"), "public_smokes": smokes,
        "provider_called": False, "native_model_qualification_inherited": False,
        **images.image_source_exclusion_fields(file_pin(output / "client-inventory-probe.json"))}
    write_json(output / "image-qualification.json", qualification)
    payload = images.qualified_lock_payload(spec.repo_id, image_content_id=image_id,
        build_manifest=build_pin, qualification_manifest=file_pin(output / "image-qualification.json"), data_root=ROOT)
    write_json(output / "solver-image.lock.json", payload)
    binding = images.read_image_binding(output / "solver-image.lock.json", data_root=ROOT)
    images.validate_image_binding(binding, repo_spec=spec, require_qualified=True)
    return binding


def _copy_baseline_certificate(origin, destination, *, expected_qualifier_sha256):
    """Copy exact observed bytes; a new provider does not imply a new evaluation."""
    destination.mkdir(parents=True)
    origin_pins = {}
    for name in ("request.json", "result.json", "qualify.py"):
        source = origin / name
        _require(source.is_file() and not source.is_symlink(), "complete ordinary natural baseline certificate required")
        raw = source.read_bytes()
        (destination / name).write_bytes(raw)
        origin_pins[name] = file_pin(source)
    request = json.loads((destination / "request.json").read_bytes())
    result = json.loads((destination / "result.json").read_bytes())
    _require(sha((destination / "qualify.py").read_bytes()) == expected_qualifier_sha256
             and result.get("request_sha256") == sha((destination / "request.json").read_bytes())
             and request.get("qualifier_sha256") == expected_qualifier_sha256
             and request.get("evaluation_timeout_seconds") == 180,
             "reused natural baseline qualifier/request identity changed")
    return result, origin_pins


def _baseline_request_valid(request, *, core, task_id, image_id, qualifier_sha256, scopes):
    expected = core["tasks"][task_id]
    return (request.get("qualification_kind") == "baseline" and request.get("provider_called") is False
        and request.get("reference_content_exported") is False and request.get("image_content_id") == image_id
        and request.get("scenario_id") == core["scenario_id"] and request.get("task_id") == task_id
        and request.get("revision") == expected["repository_revision"]
        and request.get("projection_sha256") == expected["projection_sha256"]
        and request.get("qualifier_sha256") == qualifier_sha256 and request.get("evaluation_timeout_seconds") == 180
        and request.get("task_interpreter_policy") == core["task_interpreters"][task_id]
        and all(request.get(name.removesuffix("_scope") + "_scope") == (scope.metadata() if scope is not None else None)
                for name, scope in scopes.items()))


def _natural_invocations_valid(invocations, task_rows):
    expected = {(row["task_id"], partition): 1 if row["initial_" + partition] == "fail" else 0
                for row in task_rows for partition in ("target", "regression")}
    groups = {}
    for invocation in invocations:
        key = (invocation.get("task_id"), invocation.get("partition"))
        if invocation.get("kind") != "baseline" or key not in expected:
            return False
        groups.setdefault(key, []).append(invocation.get("process_exit_code"))
    return set(groups) == set(expected) and all(values and all(type(v) is int and v == expected[key] for v in values)
                                                for key, values in groups.items())


def _read_pinned_bytes(pin):
    _require(type(pin) is dict and set(pin) == {"path", "sha256"}
             and type(pin["path"]) is str and not Path(pin["path"]).is_absolute()
             and ".." not in Path(pin["path"]).parts, "ordinary contained pinned artifact required")
    path = ROOT / pin["path"]
    _require(not any(p.is_symlink() for p in (path, *path.parents)) and path.is_file(), "pinned artifact missing or symlinked")
    raw = path.read_bytes()
    _require(sha(raw) == pin["sha256"], "pinned artifact content changed")
    return raw


def _replay_natural_execution(pin, task_rows):
    """Replay the actual exit/stream witnesses before reusing natural baselines."""
    execution = json.loads(_read_pinned_bytes(pin))
    _require(execution.get("schema") == "rsi-memory-v1.new-five-natural-baseline-execution/v1"
        and execution.get("instrument_junit") is False
        and _natural_invocations_valid(execution.get("actual_invocations", []), task_rows),
        "canonical natural baseline execution witness is invalid")
    streams = json.loads(_read_pinned_bytes(execution["streams"]))
    _require(streams.get("instrument_junit") is False and streams.get("inherited_junit_environment") is False
        and streams.get("instrumentation_scope") == "none" and streams.get("junit_counts") == []
        and sha(_read_pinned_bytes(streams.get("instrumenter_source"))) == streams.get("instrumenter_source_sha256"),
        "canonical baseline was instrumented or its observer archive changed")
    invocations = execution["actual_invocations"]
    actual = streams.get("streams", [])
    _require(type(actual) is list and len(actual) == len(invocations)
        and [r.get("ordinal") for r in invocations] == list(range(1, len(invocations) + 1)),
        "canonical baseline actual invocation witness is incomplete")
    for row, observed in zip(invocations, actual):
        _require(observed.get("ordinal") == observed.get("invocation_ordinal") == row["ordinal"]
            and observed.get("process_exit_code") == row["process_exit_code"]
            and observed.get("docker_logs_exit_code") == 0,
            "canonical baseline actual process exit witness changed")
        for key in ("stdout", "stderr"):
            witness = observed.get(key, {})
            raw_path = Path(execution["streams"]["path"]).parent / ("invocation-" + str(row["ordinal"]).zfill(4) + "-" + key + ".raw")
            raw = _read_pinned_bytes({"path": raw_path.as_posix(), "sha256": witness.get("sha256")})
            _require(type(witness.get("bytes")) is int and witness["bytes"] == len(raw), "canonical baseline sealed stream size changed")
    return execution


def prepare_provider_preflight(spec, output, *, binding=None, natural_baseline_preflight=None):
    """Actual natural baselines plus provider-specific, mounted-source smokes."""
    from agent_memory_lab.execution.container_image_admission import inspect_and_admit_container_image
    from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
    from agent_memory_lab.experiment_orchestrator.memory_probe_environment import admit_probe_solver_image
    from tools.rsi_memory_study import qualify, task_environment as task_env
    from tools.rsi_memory_study.five_repo_qualification import qualification_verdicts_valid
    from tools.rsi_memory_study.multirepo_inventory import verify_repo_files
    from tools.rsi_memory_study.run_sequence import canonical
    from tools.rsi_memory_study.xarray_environment import owned_probe
    output = _new_output(output)
    inventory = verify_repo_files(spec)
    write_json(output / "inventory.json", inventory)
    env_pin = {"path": spec.task_environment_manifest_path, "sha256": spec.task_environment_manifest_sha256}
    proof = task_env.verify_task_environment(ROOT, env_pin, expected_scenario_id=spec.scenario_id, expected_task_ids=spec.task_ids)
    write_json(output / "task-environment-admission.json", proof)
    core = proof["core"]
    formal = admit_probe_solver_image(output / "formal-image-admission", lock_path=ROOT / spec.solver_lock_path)
    _require(formal.image_content_id == spec.image_content_id, "canonical formal evaluator image changed")
    agent_image = formal.image_content_id
    if binding is not None:
        from tools.rsi_memory_study import codex_multirepo_images as images
        images.validate_image_binding(binding, repo_spec=spec, require_qualified=True)
        agent = inspect_and_admit_container_image(images.codex_sequence_image_admission_request(
            ROOT / binding.solver_lock_path, data_root=ROOT), docker_client_root=output / "agent-image-admission")
        images.require_admitted_codex_image(agent, binding=binding, repo_spec=spec)
        agent_image = agent.image_content_id
    scope_arguments = _scopes(core, formal.image_content_id)
    builder = lambda catalog, original_id, projection: task_env._build_catalog(catalog, original_id, projection, core, formal)
    origins = None
    if natural_baseline_preflight is not None:
        from tools.rsi_memory_study.run_multirepo import require_preflight
        _require(binding is not None, "only a Codex agent overlay may reuse the exact canonical Claude natural baseline")
        origin_path = Path(natural_baseline_preflight)
        require_preflight(origin_path, spec, inventory)
        origin_closure = json.loads(origin_path.read_bytes())
        _require(origin_closure.get("natural_baseline_instrumented") is False
                 and origin_closure.get("natural_baseline_execution_valid") is True,
                 "only an actually observed uninstrumented natural baseline can be reused")
        origin_proof = json.loads((origin_path.parent / "task-environment-admission.json").read_bytes())
        _require(origin_proof == proof, "canonical baseline environment/core identity changed")
        origin_results = json.loads((origin_path.parent / "results.json").read_bytes())
        _replay_natural_execution(origin_closure.get("natural_baseline_execution"), origin_results["tasks"])
        origins = {row["task_id"]: ROOT / row["baseline_result"]["path"] for row in origin_results["tasks"]}
    rows = []
    with opaque_grader_streams(output / "natural-baseline-private-grader-raw", instrument_junit=False) as invocations:
        for task_id in spec.task_ids:
            folder = output / task_id
            origin_pins = None
            if origins is None:
                baseline = qualify.qualify_task(spec.scenario_id, task_id, folder,
                    scenario_root=ROOT / core["scenario_root"], catalog_builder=builder,
                    evaluation_timeout_seconds=180, reference_smoke=False,
                    task_interpreter_policy=core["task_interpreters"][task_id], **scope_arguments)
                candidate = folder / "candidate"
            else:
                origin = origins[task_id].parent
                baseline, origin_pins = _copy_baseline_certificate(origin, folder,
                    expected_qualifier_sha256=sha(qualify._QUALIFIER_SOURCE_BYTES))
                candidate = origin / "candidate"
            _require(candidate_tree_sha256(candidate,
                public_repository_link_scope=scope_arguments["public_repository_link_scope"]) == baseline.get("snapshot_sha256"),
                "natural baseline public candidate changed")
            request = json.loads((folder / "request.json").read_bytes())
            _require(_baseline_request_valid(request, core=core, task_id=task_id, image_id=formal.image_content_id,
                qualifier_sha256=sha(qualify._QUALIFIER_SOURCE_BYTES), scopes=scope_arguments),
                "natural baseline request no longer matches the exact canonical task/core/scope")
            expected = core["task_interpreters"][task_id]
            smoke = owned_probe(agent_image, _smoke_script(spec.repo_id), executable="python", candidate=candidate, timeout=90)
            smoke.update(agent_image_content_id=agent_image, formal_evaluator_image_content_id=formal.image_content_id)
            write_json(folder / "public-import-smoke.json", smoke)
            ready = (baseline.get("status") == "completed" and baseline.get("owned_cleanup_proven") is True
                and baseline.get("provider_called") is False and baseline.get("exception_type") is None
                and baseline.get("infrastructure_failure_reason") is None
                and all(baseline.get(flag) is True for flag in ("guard_assets_verified", "evaluator_containers_removed",
                    "evaluator_quiescent", "snapshot_unchanged", "all_evaluators_network_none"))
                and qualification_verdicts_valid("baseline", baseline.get("partition_statuses"), spec.scenario_id)
                and _smoke_valid(smoke, agent_image, expected))
            row = {"repo": spec.repo_id, "task_id": task_id, "ready": bool(ready),
                "initial_target": baseline.get("partition_statuses", {}).get("target"),
                "initial_regression": baseline.get("partition_statuses", {}).get("regression"),
                "baseline_result": file_pin(folder / "result.json"), "solver_smoke": file_pin(folder / "public-import-smoke.json")}
            if origin_pins is not None:
                row["canonical_natural_baseline_origin"] = origin_pins
            rows.append(row)
            results = {"repo_spec": spec.metadata(), "tasks": rows}
            if binding is not None:
                results["codex_image_binding"] = binding.metadata()
            # Progress is an append-only series; the final results file is exclusive.
            write_json(output / ("progress-" + str(len(rows)).zfill(2) + ".json"), results)
            _require(ready, "new-five natural baseline or actual provider agent source smoke failed")
    if origins is None:
        _require(_natural_invocations_valid(invocations, rows), "natural baseline actual exit witness disagrees with partition verdicts")
        execution = {"schema": "rsi-memory-v1.new-five-natural-baseline-execution/v1", "instrument_junit": False,
            "actual_invocations": [{key: row.get(key) for key in ("ordinal", "task_id", "kind", "partition", "process_exit_code")}
                                   for row in invocations],
            "streams": file_pin(output / "natural-baseline-private-grader-raw/streams.json")}
    else:
        execution = {"schema": "rsi-memory-v1.new-five-natural-baseline-certificate-reuse/v1",
            "origin_preflight": file_pin(origin_path), "origin_execution": origin_closure["natural_baseline_execution"],
            "same_canonical_image_core_qualifier_request": True, "new_formal_containers_claimed": False}
    write_json(output / "natural-baseline-execution.json", execution)
    write_json(output / "results.json", results)
    closure = {"status": "READY", "repo": spec.repo_id, "planned_tasks": len(spec.task_ids), "checked_tasks": len(rows),
        "provider_called": False, "reference_loaded": False, "results_sha256": sha((output / "results.json").read_bytes()),
        "inventory_sha256": sha((output / "inventory.json").read_bytes()), "natural_baseline_instrumented": False,
        "natural_baseline_execution_valid": True, "natural_baseline_execution": file_pin(output / "natural-baseline-execution.json")}
    if binding is not None:
        closure.update(schema="rsi-memory-v1.codex-multirepo-environment-preflight/v1",
                       codex_image_binding_sha256=canonical(binding.metadata()))
    write_json(output / "closure.json", closure)
    if binding is None:
        from tools.rsi_memory_study.run_multirepo import require_preflight
        require_preflight(output / "closure.json", spec, inventory)
    else:
        from tools.rsi_memory_study.run_multirepo_codex import require_preflight
        require_preflight(output / "closure.json", spec, inventory, binding)
    return closure
