"""Run a registered nine-repository T/R evaluator on one supplied candidate.

This is a new provider-free invocation, not a qualification, historical replay,
or a reference-solution runner. Selected private task assets are consumed only
inside the existing trusted loader/evaluator. No selectors, test bodies, native
solver output, evaluator stdout/stderr, or reference implementation are exported.
Importing this module performs no runtime admission, Docker or dataset access.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import time
import uuid

SCHEMA = "memory-rule-search.repository-checks/v1"
REPOSITORIES = ("sympy", "sphinx", "pandas", "xarray", "pytest", "pylint",
                "scikit-learn", "matplotlib", "astropy")


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2)
        stream.write("\n")


def _paths(candidate, output):
    candidate, output = Path(candidate), Path(output)
    if candidate.is_symlink() or not candidate.is_dir():
        raise ValueError("candidate must be a real directory")
    candidate, output = candidate.resolve(strict=True), output.resolve()
    if output.exists():
        raise ValueError("check output must not already exist")
    if output.is_relative_to(candidate) or candidate.is_relative_to(output):
        raise ValueError("candidate and check output must be disjoint")
    return candidate, output


def _partition_value(status):
    return True if status == "pass" else False if status == "fail" else None


def _score_metadata(partitions, lifecycle, *, error_type, infrastructure_present,
                    target_only_evidence):
    """Keep independent R observation without relaxing any global safety gate."""
    if type(target_only_evidence) is not bool:
        raise ValueError("target_only_evidence must be an exact boolean")
    safe = error_type is None and infrastructure_present is False
    safe = safe and bool(lifecycle) and all(value is True for value in lifecycle.values())
    target, regression = (_partition_value(partitions.get(partition))
                          for partition in ("target", "regression"))
    valid = safe and target is not None and (target_only_evidence or regression is not None)
    return valid, target if valid else None, regression if valid else None


def _scalar_observations(result):
    from agent_memory_lab.models.evaluation import EvaluationInvocationScalar

    # Select only the trusted producer's fixed process code. Never inspect
    # stdout/stderr or expose private test/invocation identifiers.
    exits = {detail.invocation_id: detail.process_exit_code for detail in result.private_result.details}
    return [
        EvaluationInvocationScalar(index, observation.partition, observation.execution_state,
                                   exits.get(observation.invocation_id)).as_dict()
        for index, observation in enumerate(result.private_result.snapshot.observations, 1)
    ]


def run_checks(repo_id, task_id, candidate, output, *, extension_manifest=None,
               extension_sha256=None, evaluation_timeout_seconds=180, target_only_evidence=False):
    """Evaluate exactly one registered task, preserving independent T/R verdicts.

    ``candidate`` must already be quiescent. It is never written: a fresh
    snapshot omitting .git is copied like WorkspaceManager's evaluation freeze.
    Source and snapshot hashes are checked before/after. Every call needs a new
    output. This function may run offline evaluator Docker containers and image
    metadata admission, but never a provider, OAuth, Study or reference loader.
    """
    if type(repo_id) is not str or repo_id not in REPOSITORIES:
        raise ValueError("only the nine declared repositories are supported")
    if type(target_only_evidence) is not bool:
        raise ValueError("target_only_evidence must be an exact boolean")
    if (extension_manifest is None) != (extension_sha256 is None):
        raise ValueError("extension path and digest must be supplied together")
    if type(task_id) is not str or not task_id:
        raise ValueError("exact registered task ID required")
    if type(evaluation_timeout_seconds) is not int or not 11 <= evaluation_timeout_seconds <= 180:
        raise ValueError("evaluation budget must be an exact integer from 11 to 180 seconds")
    candidate, output = _paths(candidate, output)
    output.mkdir(parents=True, exist_ok=False)
    identity = "rsi-repo-check-" + uuid.uuid4().hex[:16]
    started = time.monotonic()
    phase = "registered_environment_metadata"
    runner = environment = execution = None
    source_before = snapshot_before = None
    source_unchanged = snapshot_unchanged = None
    scope = None
    partition_statuses, scalars, commitments = {}, [], {}
    error_type = None
    snapshot = output / "candidate"

    try:
        from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
        from agent_memory_lab.execution.new_five_native_build import scope_from_core as native_from_core
        from agent_memory_lab.execution.new_five_matplotlib_artifacts import scope_from_core as artifact_from_core
        from agent_memory_lab.execution.new_five_pytest_cache import scope_from_core as cache_from_core
        from agent_memory_lab.execution.new_five_public_links import scope_from_core as links_from_core
        from agent_memory_lab.experiment_orchestrator.learning_production_application import load_frozen_learning_runtime
        from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import probe_policies, project_probe_catalog
        from agent_memory_lab.experiment_orchestrator.memory_probe_environment import admit_probe_solver_image
        from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
        from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task, probe_task_content_sha256
        from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
        from agent_memory_lab.implementations.execution.docker import (
            DockerExecutionEnvironment, RepositoryRevisionEvaluatorBinding, _subprocess_runner,
        )
        from agent_memory_lab.models.evaluation import (
            EvaluationPhase, EvaluationPhaseRequest, EvaluatorSemanticDescriptor,
            derive_evaluation_partition_verdicts, validate_evaluation_result_for_request,
        )
        from tools.rsi_memory_study.five_repo_inventory import NEW_REPO_IDS, load_extension
        from tools.rsi_memory_study.multirepo_inventory import (
            CATALOG_PATH, CATALOG_SHA256, ROOT, SCENARIO_ROOT, repo_spec, verify_repo_files,
        )
        from tools.rsi_memory_study.qualify import _OwnedEvaluatorCommands
        from tools.rsi_memory_study.task_environment import _build_catalog, verify_task_environment

        # The official extension loader verifies the known five selected public
        # metadata rows. Only the explicitly requested task is projected below.
        if extension_manifest is not None:
            load_extension(Path(extension_manifest), extension_sha256)
        elif repo_id in NEW_REPO_IDS:
            raise ValueError("new-five repositories require an explicit pinned extension")
        spec = repo_spec(repo_id)
        if task_id not in spec.task_ids:
            raise ValueError("task is outside the registered environment")
        inventory = verify_repo_files(spec)
        core = proof = pin = None
        if spec.catalog_mode == "task-environment":
            pin = {"path": spec.task_environment_manifest_path,
                   "sha256": spec.task_environment_manifest_sha256}
            if repo_id == "matplotlib":
                from .matplotlib_evidence_view import matplotlib_evidence_view

                with matplotlib_evidence_view(ROOT, pin) as (view_root, recovery):
                    proof = verify_task_environment(view_root, pin,
                        expected_scenario_id=spec.scenario_id, expected_task_ids=spec.task_ids)
                    recovery["unchanged_verifier_completed"] = True
                commitments["historical_environment_evidence_view"] = recovery
            else:
                proof = verify_task_environment(ROOT, pin, expected_scenario_id=spec.scenario_id,
                                                expected_task_ids=spec.task_ids)
            core = proof["core"]
            scope = links_from_core(core)
            scenario_root = ROOT / core["scenario_root"]
        elif spec.catalog_mode == "standard":
            scenario_root = ROOT / SCENARIO_ROOT / spec.scenario_id
        else:
            raise ValueError("unsupported registered catalog mode")
        source_before = candidate_tree_sha256(candidate, public_repository_link_scope=scope)
        commitments.update(
            extension_manifest_sha256=extension_sha256, environment_manifest=pin,
            solver_lock_sha256=spec.solver_lock_sha256,
            diagnostic_solver_image_content_id=spec.image_content_id, scenario_id=spec.scenario_id,
            catalog_mode=spec.catalog_mode,
            original_catalog={"path": CATALOG_PATH, "sha256": CATALOG_SHA256},
            public_inventory_sha256=hashlib.sha256(json.dumps(
                inventory, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest(),
            supplied_candidate_sha256=source_before,
        )
        phase = "selected_task_projection"
        scenario = load_probe_task(scenario_root, task_id)
        projection_sha = probe_task_content_sha256(scenario)
        if core is not None and projection_sha != core["tasks"][task_id]["projection_sha256"]:
            raise ValueError("selected task projection changed")
        source = scenario.coding_tasks[0].repository_source
        if source is None:
            raise ValueError("registered task has no repository revision")
        phase = "formal_image_metadata_admission"
        runtime = load_frozen_learning_runtime()  # Metadata-only official loader; no suite expansion.
        parent = runtime.execution_environment_runtime.construction_spec.evaluator.catalog
        if core is not None:
            image = admit_probe_solver_image(output / "formal-image-admission",
                                             lock_path=ROOT / spec.solver_lock_path)
            if image.image_content_id != spec.image_content_id or proof["image_content_id"] != spec.image_content_id:
                raise ValueError("admitted formal image differs")
            catalog = _build_catalog(parent, spec.scenario_id, scenario, core, image)
        else:
            # Original revision routes retain their original *formal* images,
            # including all seven Sphinx versions and Pandas's 4 GiB profile.
            # A solver/agent image must never replace one of these routes.
            catalog = project_probe_catalog(parent, spec.scenario_id, scenario)
            image = catalog.routes[0].image
        route = catalog.routes[0]
        native_scope = native_from_core(core, formal_image_content_id=image.image_content_id) if core is not None else None
        artifact_scope = artifact_from_core(core, formal_image_content_id=image.image_content_id) if core is not None else None
        cache_scope = cache_from_core(core, formal_image_content_id=image.image_content_id) if core is not None else None
        if scope is not None:
            scope.require_scenario(scenario)
        if native_scope is not None:
            native_scope.require_task(task_id)
            native_scope.require_image(image.image_reference, formal=True)
        if cache_scope is not None:
            cache_scope.require_scenario(scenario)
            cache_scope.require_task(task_id)
            cache_scope.require_image(image.image_reference, formal=True)
        commitments.update(
            image_content_id=image.image_content_id,
            task_projection_sha256=projection_sha, repository_revision=source.revision,
            evaluator_catalog_sha256=catalog.content_sha256,
            evaluator_configuration_sha256=catalog.configuration_sha256,
            core_task_commitment=core["tasks"][task_id] if core is not None else None,
            public_repository_link_scope=scope.metadata() if scope is not None else None,
            new_five_native_build_scope=native_scope.metadata() if native_scope is not None else None,
            pytest_cache_execution_scope=cache_scope.metadata() if cache_scope is not None else None,
            matplotlib_diagnostic_artifact_scope=artifact_scope.metadata() if artifact_scope is not None else None,
        )
        phase = "candidate_snapshot"
        shutil.copytree(candidate, snapshot, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        snapshot_before = candidate_tree_sha256(snapshot, public_repository_link_scope=scope)
        if snapshot_before != source_before:
            raise ValueError("candidate copy changed content")
        invocations = scenario.learning_evaluation_invocation_plan_for_task(1)
        task = ProbeTask(spec.scenario_id, task_id)
        plan = ProbePlan(identity, (ProbeEpisode(
            "candidate", ProbeTask(spec.scenario_id, "offline-check-source"), task,
        ),), arms=("none",),
                         evaluation_timeout_seconds=evaluation_timeout_seconds)
        policies, _ = probe_policies(plan, source=False,
                                     required_invocation_count=invocations.required_invocation_count,
                                     evaluation_cap_seconds=evaluation_timeout_seconds)
        runner = _OwnedEvaluatorCommands(_subprocess_runner, identity, native_scope=native_scope,
                                         pytest_cache_scope=cache_scope)
        environment = DockerExecutionEnvironment(
            agent_image=image.image_reference,
            evaluator_bindings=(RepositoryRevisionEvaluatorBinding(
                repository_revision=source.revision, evaluator_image=image.image_reference,
                evaluator=SWEBenchEvaluator(), resources=route.resources),),
            command_runner=runner, production_run_id=identity,
        )
        if native_scope is not None:
            environment.configure_new_five_native_build(native_scope)
        if scope is not None:
            environment.configure_public_repository_links(scope)
        if artifact_scope is not None:
            environment.configure_matplotlib_diagnostic_artifacts(artifact_scope)
        if cache_scope is not None:
            environment.configure_pytest_cache_execution(cache_scope)
        request = EvaluationPhaseRequest(
            snapshot_id=identity, phase=EvaluationPhase.ATTEMPT, task_position=1, attempt_number=1,
            candidate_snapshot=snapshot, scenario_bundle_root=scenario.bundle_root,
            authoritative_guards=scenario.guards_for_task(1), invocation_plan=invocations,
            policy_resolution_id=identity + ":policy", policies=policies,
            candidate_python_path=scenario.candidate_python_path, repository_source=source,
            evaluator_semantic_descriptor=EvaluatorSemanticDescriptor(
                evaluator_id=catalog.evaluator_id,
                evaluator_runtime_sha256=image.image_content_id.removeprefix("sha256:"),
                evaluator_configuration_sha256=catalog.configuration_sha256),
        )
        _write(output / "request.json", {
            "schema": SCHEMA, "repo_id": repo_id, "task_id": task_id,
            "phase": "attempt", "evaluation_timeout_seconds": evaluation_timeout_seconds,
            "target_only_evidence": target_only_evidence,
            "commitments": commitments, "provider_called": False,
            "adapter_sha256": _sha(__file__),
        })
        phase = "formal_evaluation"
        execution = environment.run_evaluation_phase(request)
        phase = "typed_result_validation"
        validate_evaluation_result_for_request(execution.result, request)
        partition_statuses = {
            verdict.partition.value: verdict.status.value
            for verdict in derive_evaluation_partition_verdicts(execution.result.private_result.snapshot.observations)
        }
        scalars = _scalar_observations(execution.result)
    except Exception as error:
        error_type = type(error).__name__
    finally:
        if runner is not None:
            runner.cleanup()
        if source_before is not None:
            try:
                source_unchanged = source_before == candidate_tree_sha256(candidate, public_repository_link_scope=scope)
                snapshot_unchanged = snapshot_before is not None and snapshot_before == candidate_tree_sha256(
                    snapshot, public_repository_link_scope=scope)
            except Exception as error:
                if error_type is None:
                    phase, error_type = "snapshot_verification", type(error).__name__

    result = execution.result if execution is not None else None
    lifecycle = {
        "guard_assets_verified": result.guard_assets_verified if result is not None else None,
        "evaluator_containers_removed": runner.cleanup_proven and result.evaluator_containers_removed
        if runner is not None and result is not None else False,
        "evaluator_quiescent": runner.cleanup_proven and environment.learning_evaluation_quiescent
        if runner is not None and environment is not None else False,
        "owned_cleanup_proven": runner.cleanup_proven if runner is not None else False,
        "all_evaluators_network_none": bool(runner.records) and all(row["network_none"] for row in runner.records)
        if runner is not None else False,
        "input_candidate_unchanged": source_unchanged,
        "evaluation_snapshot_unchanged": snapshot_unchanged,
    }
    infrastructure = result.infrastructure_failure_reason if result is not None else None
    valid, target, regression = _score_metadata(
        partition_statuses, lifecycle, error_type=error_type,
        infrastructure_present=infrastructure is not None, target_only_evidence=target_only_evidence,
    )
    report = {
        "schema": SCHEMA, "repo_id": repo_id, "task_id": task_id, "run_id": identity,
        "status": "completed" if valid else "infrastructure_failed",
        "target": target, "regression": regression,
        "target_only_evidence": target_only_evidence,
        "partition_statuses": partition_statuses, "lifecycle": lifecycle,
        "failure_phase": phase if not valid else None, "exception_type": error_type,
        "infrastructure_failure_present": infrastructure is not None,
        "commitments": commitments, "invocation_scalars": scalars,
        "owned_evaluator_cleanup": runner.records if runner is not None else [],
        "elapsed_seconds": time.monotonic() - started, "provider_called": False,
        "reference_solution_loaded": False, "private_content_exported": False,
        "adapter_sha256": _sha(__file__),
    }
    _write(output / "result.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", choices=REPOSITORIES, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--extension-manifest", type=Path)
    parser.add_argument("--extension-sha256")
    parser.add_argument("--evaluation-timeout-seconds", type=int, default=180)
    parser.add_argument("--target-only-evidence", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = run_checks(args.repo, args.task_id, args.candidate, args.output,
                            extension_manifest=args.extension_manifest,
                            extension_sha256=args.extension_sha256,
                            evaluation_timeout_seconds=args.evaluation_timeout_seconds,
                            target_only_evidence=args.target_only_evidence)
    except (OSError, ValueError) as error:
        parser.exit(2, f"repository checks rejected: {type(error).__name__}\n")
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return int(report["status"] != "completed")


if __name__ == "__main__":
    raise SystemExit(main())
