"""Evaluate unchanged bundled task entries without any model or network access."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator.learning_production_application import (
    SCENARIO_STORE_PATH, load_frozen_learning_runtime,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_application import _write_json
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import (
    probe_policies, project_probe_catalog,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import (
    ProbeEpisode, ProbePlan, ProbeTask,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import (
    load_probe_task, probe_task_content_sha256,
)
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.implementations.execution.docker import (
    DockerExecutionEnvironment, RepositoryRevisionEvaluatorBinding, _subprocess_runner,
)
from agent_memory_lab.models.evaluation import (
    EvaluationPhase, EvaluationPhaseRequest, EvaluatorSemanticDescriptor,
    derive_evaluation_partition_verdicts, validate_evaluation_result_for_request,
)

_QUALIFIER_SOURCE_BYTES = Path(__file__).read_bytes()


class _OwnedEvaluatorCommands:
    """Remember our create results even if inherited evaluator tracking unwinds."""

    _LABEL = "agent-memory-lab.rsi-baseline-owner"

    def __init__(self, delegate, identity: str, native_scope=None, pytest_cache_scope=None):
        self.delegate, self.identity = delegate, identity
        self.native_scope = native_scope
        self.pytest_cache_scope = pytest_cache_scope
        self.records = []

    @staticmethod
    def _absent(result):
        return result.returncode != 0 and any(
            text in result.stderr.lower() for text in ("no such container", "no such object"))

    def __call__(self, arguments, timeout):
        arguments = tuple(arguments)
        if arguments[:2] == ("docker", "create"):
            if arguments[arguments.index("--network") + 1] != "none":
                raise ValueError("baseline evaluator must have no network")
            name = arguments[arguments.index("--name") + 1]
            if (not re.fullmatch(r"agent-memory-lab-evaluator-[a-f0-9]{32}", name)
                    or any(row["name"] == name for row in self.records)):
                raise ValueError("baseline evaluator requires a fresh owned name")
            row = {"name": name, "container_id": None, "created": False,
                   "removed": False, "network_none": True}
            if self.native_scope is not None:
                from agent_memory_lab.execution.new_five_native_build import formal_native_command_observation
                row["native_build_execution"] = formal_native_command_observation(arguments)
            if self.pytest_cache_scope is not None:
                from agent_memory_lab.execution.new_five_pytest_cache import formal_cache_command_observation
                row["pytest_cache_execution"] = formal_cache_command_observation(arguments, self.pytest_cache_scope)
            self.records.append(row)
            arguments = (*arguments[:2], "--label", f"{self._LABEL}={self.identity}", *arguments[2:])
            result = self.delegate(arguments, timeout)
            if result.returncode == 0:
                container_id = result.stdout.strip()
                if not re.fullmatch(r"[a-f0-9]{64}", container_id):
                    raise ValueError("baseline evaluator create identity is invalid")
                row.update(container_id=container_id, created=True)
            return result
        if arguments[:3] == ("docker", "rm", "-f"):
            deadline = time.monotonic() + timeout
            row = next((row for row in self.records
                        if arguments[-1] in (row["name"], row["container_id"])), None)
            if row is None:
                raise ValueError("baseline cleanup may remove only its own evaluator")
            # A successful create binds an immutable Docker ID. An uncertain
            # creation has only a name, so prove the label before removing it.
            if row["container_id"] is None:
                status = self._inspect_uncertain(row, timeout)
                if status == "absent":
                    row["removed"] = True
                    return subprocess.CompletedProcess(arguments, 0, "", "")
                if status != "owned":
                    return subprocess.CompletedProcess(arguments, 1, "", "cleanup ownership unproven")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return subprocess.CompletedProcess(arguments, 1, "", "cleanup deadline exhausted")
            result = self.delegate(("docker", "rm", "-f", row["container_id"]), remaining)
            row["removed"] = result.returncode == 0 or self._absent(result)
            return result
        return self.delegate(arguments, timeout)

    def _inspect_uncertain(self, row, timeout):
        result = self.delegate(("docker", "inspect", "--type", "container", "--format",
            '{{json (index .Config.Labels "' + self._LABEL + '")}} {{.Id}}', row["name"]), timeout)
        if self._absent(result):
            return "absent"
        fields = result.stdout.strip().split()
        if (result.returncode == 0 and len(fields) == 2
                and fields[0] == json.dumps(self.identity)
                and re.fullmatch(r"[a-f0-9]{64}", fields[1])):
            row["container_id"] = fields[1]
            return "owned"
        return "unproven"

    def cleanup(self, timeout=30):
        deadline = time.monotonic() + timeout
        for row in self.records:
            if row["removed"]:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                row["cleanup_error_type"] = "CleanupDeadline"
                continue
            try:
                self(("docker", "rm", "-f", row["container_id"] or row["name"]), min(5, remaining))
            except Exception as error:
                row["cleanup_error_type"] = type(error).__name__

    @property
    def cleanup_proven(self):
        return all(row["removed"] for row in self.records)


def _apply_reference_overlay(scenario, task_id: str, candidate: Path) -> None:
    """Apply the trusted reference loader without exporting its text or paths."""
    solution = ReferenceSolutionAgent(
        scenario.bundle_root / "private/reference_solutions")._load_solution(task_id)
    for relative, content in solution:
        if (relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts
                or not relative.parts):
            raise ValueError("invalid opaque reference overlay")
        destination = candidate.joinpath(*relative.parts)
        if any(path.is_symlink() for path in (destination, *destination.parents)
               if path == candidate or candidate in path.parents):
            raise ValueError("opaque reference overlay cannot traverse symlinks")
        if not destination.resolve().is_relative_to(candidate.resolve()):
            raise ValueError("opaque reference overlay escaped candidate")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")


def qualify_task(scenario_id: str, task_id: str, output: Path, *,
                 scenario_root: Path | None = None, catalog_builder=None,
                 reference_smoke: bool = False,
                 evaluation_timeout_seconds: int = 120, new_five_native_build_scope=None,
                 task_interpreter_policy: dict | None = None, public_repository_link_scope=None,
                 pytest_cache_execution_scope=None) -> dict:
    """Qualify a pinned entry, with explicit diagnostic-only injection seams.

    Default callers retain their existing static scenario/catalog behavior.
    The optional reference smoke is harness-only and removes its candidate.
    """
    if type(reference_smoke) is not bool or type(evaluation_timeout_seconds) is not int or not 1 <= evaluation_timeout_seconds <= 1800:
        raise ValueError("invalid qualification mode or evaluation budget")
    task = ProbeTask(scenario_id, task_id)
    output = output.resolve()
    if output.exists():
        raise ValueError("baseline evidence directory must be new")
    scenario = load_probe_task(scenario_root or SCENARIO_STORE_PATH / scenario_id, task_id)
    runtime = load_frozen_learning_runtime()
    catalog = (catalog_builder or project_probe_catalog)(
        runtime.execution_environment_runtime.construction_spec.evaluator.catalog,
        scenario_id, scenario)
    route = catalog.routes[0]
    source = scenario.coding_tasks[0].repository_source
    if source is None:
        raise ValueError("baseline needs a pinned bundled revision")
    if pytest_cache_execution_scope is not None:
        from agent_memory_lab.execution.new_five_pytest_cache import NewFivePytestCacheScope
        if (type(pytest_cache_execution_scope) is not NewFivePytestCacheScope
                or pytest_cache_execution_scope.scenario_id != scenario_id):
            raise ValueError("exact finite Pytest cache scope required for qualification")
        pytest_cache_execution_scope.require_scenario(scenario)
        pytest_cache_execution_scope.require_task(task_id)
        pytest_cache_execution_scope.require_image(route.image.image_reference, formal=True)
    if public_repository_link_scope is not None:
        from agent_memory_lab.execution.new_five_public_links import NewFivePublicLinkScope
        if type(public_repository_link_scope) is not NewFivePublicLinkScope:
            raise TypeError("exact public repository link scope required")
        public_repository_link_scope.require_scenario(scenario)
    if task_interpreter_policy is not None:
        from tools.rsi_memory_study.task_interpreters import validate_task_interpreters
        validate_task_interpreters({task_id: task_interpreter_policy}, scenario_id=scenario_id, task_ids=(task_id,))
    if new_five_native_build_scope is not None:
        from agent_memory_lab.execution.new_five_native_build import NewFiveNativeBuildScope
        if type(new_five_native_build_scope) is not NewFiveNativeBuildScope:
            raise ValueError("exact native build scope required for qualification")
        new_five_native_build_scope.require_task(task_id)
        new_five_native_build_scope.require_image(route.image.image_reference, formal=True)
        if (new_five_native_build_scope.scenario_id != scenario_id
                or source.revision not in new_five_native_build_scope.repository_revisions):
            raise ValueError("qualification native build task/revision differs from its exact scope")
    output.mkdir(parents=True)
    (output / "qualify.py").write_bytes(_QUALIFIER_SOURCE_BYTES)
    request_document = {
        "schema": "rsi-memory-v1.baseline-qualification/v1", "scenario_id": scenario_id,
        "task_id": task_id, "projection_sha256": probe_task_content_sha256(scenario),
        "revision": source.revision, "evaluator_catalog_sha256": catalog.content_sha256,
        "image_content_id": route.image.image_content_id, "provider_called": False,
    }
    if scenario_root is not None or catalog_builder is not None or reference_smoke:
        request_document.update(
            qualification_kind="reference" if reference_smoke else "baseline",
            qualifier_sha256=hashlib.sha256(_QUALIFIER_SOURCE_BYTES).hexdigest(),
            reference_content_exported=False,
            evaluation_timeout_seconds=evaluation_timeout_seconds)
    if new_five_native_build_scope is not None:
        request_document["new_five_native_build_scope"] = new_five_native_build_scope.metadata()
    if task_interpreter_policy is not None:
        request_document["task_interpreter_policy"] = dict(task_interpreter_policy)
    if pytest_cache_execution_scope is not None:
        request_document["pytest_cache_execution_scope"] = pytest_cache_execution_scope.metadata()
    if public_repository_link_scope is not None:
        request_document["public_repository_link_scope"] = public_repository_link_scope.metadata()
    _write_json(output / "request.json", request_document)
    candidate = output / "candidate"
    identity = "rsi-baseline-" + uuid.uuid4().hex[:16]
    runner = _OwnedEvaluatorCommands(_subprocess_runner, identity, native_scope=new_five_native_build_scope,
                                     pytest_cache_scope=pytest_cache_execution_scope)
    env = execution = before = error_type = None
    phase = "candidate_materialization"
    verdicts = {}
    started = time.monotonic()
    try:
        environment = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                           GIT_TERMINAL_PROMPT="0")
        subprocess.run(("git", "clone", "--quiet", "--no-checkout",
                        str(scenario.bundle_root / source.bundle_path), str(candidate)),
                       env=environment, check=True, capture_output=True, timeout=60)
        subprocess.run(("git", "-C", str(candidate), "checkout", "--quiet", source.revision),
                       env=environment, check=True, capture_output=True, timeout=60)
        if reference_smoke:
            phase = "opaque_reference_application"
            _apply_reference_overlay(scenario, task_id, candidate)
        invocations = scenario.learning_evaluation_invocation_plan_for_task(1)
        plan = ProbePlan("rsi-baseline-qualification", (
            ProbeEpisode("baseline", ProbeTask(scenario_id, "qualification-source"), task),
        ), arms=("none",), evaluation_timeout_seconds=evaluation_timeout_seconds)
        policies, _ = probe_policies(plan, source=False,
                                     required_invocation_count=invocations.required_invocation_count)
        env = DockerExecutionEnvironment(
            agent_image=route.image.image_reference,
            evaluator_bindings=(RepositoryRevisionEvaluatorBinding(
                repository_revision=source.revision, evaluator_image=route.image.image_reference,
                evaluator=SWEBenchEvaluator(), resources=route.resources),),
            command_runner=runner, production_run_id=identity,
        )
        if new_five_native_build_scope is not None:
            env.configure_new_five_native_build(new_five_native_build_scope)
        if pytest_cache_execution_scope is not None:
            env.configure_pytest_cache_execution(pytest_cache_execution_scope)
        if public_repository_link_scope is not None:
            env.configure_public_repository_links(public_repository_link_scope)
        request = EvaluationPhaseRequest(
            snapshot_id=identity, phase=EvaluationPhase.TASK_ENTRY, task_position=1,
            attempt_number=None, candidate_snapshot=candidate, scenario_bundle_root=scenario.bundle_root,
            authoritative_guards=scenario.guards_for_task(1), invocation_plan=invocations,
            policy_resolution_id=identity + ":policy", policies=policies,
            candidate_python_path=scenario.candidate_python_path, repository_source=source,
            evaluator_semantic_descriptor=EvaluatorSemanticDescriptor(
                evaluator_id=catalog.evaluator_id,
                evaluator_runtime_sha256=route.image.image_content_id.removeprefix("sha256:"),
                evaluator_configuration_sha256=catalog.configuration_sha256),
        )
        before = candidate_tree_sha256(candidate,
            **({"public_repository_link_scope": public_repository_link_scope}
               if public_repository_link_scope is not None else {}))
        phase = "evaluation"
        execution = env.run_evaluation_phase(request)
        phase = "evaluation_validation"
        validate_evaluation_result_for_request(execution.result, request)
        verdicts = {v.partition.value: v.status.value for v in derive_evaluation_partition_verdicts(
            execution.result.private_result.snapshot.observations)}
    except Exception as error:
        error_type = type(error).__name__
    finally:
        # This record is independent of the inherited tracking context, which
        # may already have discarded a still-existing container on exception.
        runner.cleanup()
    result_value = execution.result if execution is not None else None
    unchanged = None
    if before is not None:
        try:
            unchanged = before == candidate_tree_sha256(candidate,
                **({"public_repository_link_scope": public_repository_link_scope}
                   if public_repository_link_scope is not None else {}))
        except Exception as error:
            if error_type is None:
                phase, error_type = "snapshot_verification", type(error).__name__
    reference_removed = None
    if reference_smoke:
        try:
            if candidate.is_symlink():
                raise ValueError("reference candidate ownership changed")
            if candidate.exists():
                shutil.rmtree(candidate)
            reference_removed = not candidate.exists()
        except Exception as error:
            reference_removed = False
            if error_type is None:
                phase, error_type = "opaque_reference_cleanup", type(error).__name__
    failure = (f"{phase}_exception" if error_type is not None else
               "evaluation_infrastructure_failed"
               if result_value is not None and result_value.infrastructure_failure_reason is not None
               else "owned_evaluator_cleanup_unproven" if not runner.cleanup_proven else None)
    result = {
        "schema": "rsi-memory-v1.baseline-result/v1", "scenario_id": scenario_id,
        "task_id": task_id, "snapshot_sha256": before, "partition_statuses": verdicts,
        "status": "infrastructure_failed" if failure else "completed",
        "infrastructure_failure_reason": failure,
        "exception_type": error_type,
        "guard_assets_verified": result_value.guard_assets_verified if result_value is not None else None,
        "evaluator_containers_removed": runner.cleanup_proven and (
            result_value.evaluator_containers_removed if result_value is not None else True),
        "evaluator_quiescent": runner.cleanup_proven and env is not None and env.learning_evaluation_quiescent,
        "owned_cleanup_proven": runner.cleanup_proven,
        "owned_evaluator_cleanup": runner.records,
        "snapshot_unchanged": unchanged,
        "all_evaluators_network_none": bool(runner.records) and all(row["network_none"] for row in runner.records),
        "elapsed_seconds": time.monotonic() - started, "provider_called": False,
        "request_sha256": hashlib.sha256((output / "request.json").read_bytes()).hexdigest(),
        "hidden_test_content_exported": False,
    }
    if reference_smoke:
        result.update(qualification_kind="reference", reference_content_exported=False,
                      reference_candidate_removed=reference_removed)
    if new_five_native_build_scope is not None:
        result["new_five_native_build_scope"] = new_five_native_build_scope.metadata()
    if task_interpreter_policy is not None:
        result["task_interpreter_policy"] = dict(task_interpreter_policy)
    if pytest_cache_execution_scope is not None:
        result["pytest_cache_execution_scope"] = pytest_cache_execution_scope.metadata()
    if public_repository_link_scope is not None:
        result["public_repository_link_scope"] = public_repository_link_scope.metadata()
    valid = result["infrastructure_failure_reason"] is None and all(result[k] for k in (
        "guard_assets_verified", "evaluator_containers_removed", "evaluator_quiescent",
        "snapshot_unchanged", "all_evaluators_network_none",
    ))
    if not valid:
        result["status"] = "infrastructure_failed"
        if result["infrastructure_failure_reason"] is None:
            result["infrastructure_failure_reason"] = "qualification_evidence_unproven"
    _write_json(output / "result.json", result)
    if not valid:
        raise RuntimeError("baseline qualification has invalid evaluation evidence") from None
    print(json.dumps(result, sort_keys=True), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario_id")
    parser.add_argument("task_id")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    qualify_task(args.scenario_id, args.task_id, args.output)


if __name__ == "__main__":
    main()
