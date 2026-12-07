"""Provider-free preflight and exact-preflight execution for the new memory factorial."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from tools.memory_rule_search.loop import digest
from tools.memory_rule_search.native_eval import _write
from tools.memory_rule_search.repo_eval import _codec

from . import external_history_cli as external
from .external_history_backend import ExternalHistoryBackend
from .semantic_memory_plan import RECEIPT_SCHEMA, environment_digest, load_cohort, schedule


def _source_sha256() -> dict[str, str]:
    here = Path(__file__).parent
    modules = (
        "semantic_memory_experiment.py",
        "semantic_memory_plan.py",
        "semantic_memory_matrix.py",
        "semantic_memory_selection.py",
        "semantic_memory_writeback.py",
        "external_history_backend.py",
        "external_history_cli.py",
        "external_history_run.py",
        "external_codex_roles.py",
        "clbench_checks.py",
        "vibemembench_runtime.py",
        "sequence_roles.py",
        "ranking.py",
        "retrieval.py",
        "v2.py",
        "store.py",
        "nine_repo_sequence.py",
    )
    files = [here / name for name in modules]
    files += [
        here.parent / "memory_rule_search" / name
        for name in (
            "repo_matrix_solvers.py",
            "repo_eval.py",
            "native_eval.py",
            "capture_admission.py",
            "loop.py",
            "policy.py",
        )
    ]
    orchestrator = here.parents[1] / "src/agent_memory_lab/experiment_orchestrator"
    files += [
        orchestrator / name for name in ("memory_probe_memory.py", "memory_probe_memory_v2.py")
    ]
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}


def _backend(cohort, qualification, args):
    existing = external._backend(
        external.STUDIES["vibemembench"], cohort.manifest, qualification, args
    )
    return VibeMemoryBackend(existing.benchmark, existing.runtime, cohort.manifest, qualification)


class VibeMemoryBackend(ExternalHistoryBackend):
    """Project only the evaluated public patch into the writeback workspace."""

    def materialize_evaluated_source(self, environment, candidate, baseline, journal, result):
        from .vibemembench_runtime import _candidate_patch, _container

        formal = external._read(journal / "evaluation/receipt.json", result["evaluation_sha256"])
        case = self.runtime.case(environment.instance_id)
        cleanup = journal / "capture-projection-cleanup.json"
        request = journal / "capture-projection-request.json"
        with _container(case, request, cleanup) as (item, image_id):
            patch, ignored, candidate_tree = _candidate_patch(item, case, candidate)
        checksum = hashlib.sha256(patch).hexdigest()
        if (
            external._read(cleanup).get("absent") is not True
            or image_id != environment.image_id
            or checksum != formal["applied_patch_sha256"]
            or ignored != formal["ignored_protected_file_count"]
            or candidate_tree != result["candidate_tree_sha256"]
        ):
            raise ValueError("capture projection differs from the evaluated candidate patch")
        if not patch or len(patch) > 96 * 1024:
            return None
        applied = subprocess.run(
            ["git", "apply", "--binary", "--whitespace=nowarn", "-"],
            cwd=baseline,
            input=patch,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=60,
        )
        if applied.returncode != 0:
            raise ValueError("could not materialize the evaluated public patch for capture")
        _write(
            journal / "capture-projection.json",
            {"applied_patch_sha256": checksum, "evaluated_tree_sha256": self.tree_sha256(baseline)},
        )
        return patch.decode("utf-8", errors="replace")


def _binding(backend, task) -> dict:
    specification = backend.binding(task.instance_id)
    case = backend.runtime.case(task.instance_id)
    if not case.target_selectors or not case.regression_selectors:
        raise ValueError(f"task needs official target and regression checks: {task.instance_id}")
    return {
        **specification,
        "target_selector_count": len(case.target_selectors),
        "regression_selector_count": len(case.regression_selectors),
    }


def preflight(args) -> int:
    cohort = load_cohort(args.cohort)
    args.output.mkdir(parents=True, exist_ok=False)
    qualification = args.output / "controls"
    backend = _backend(cohort, qualification, args)
    bindings = {task.instance_id: _binding(backend, task) for task in cohort.tasks}
    result = {
        "schema": RECEIPT_SCHEMA,
        "source_sha256": _source_sha256(),
        "schedule": schedule(cohort),
        "bindings": bindings,
        "controls": {},
        "control_outcomes": {},
        "failures": {},
        "provider_calls": 0,
    }
    _codec()  # Probe the same pinned card-packet encoder used in real execution.
    if args.evaluate:
        qualification.mkdir()
        previous = None
        if args.reuse_preflight is not None:
            old_sha = external._sha(args.reuse_preflight)
            old = external._read(args.reuse_preflight, old_sha)
            if old.get("schema") != RECEIPT_SCHEMA or old.get("provider_calls") != 0:
                raise ValueError("expected a provider-free semantic matrix preflight to reuse")
            previous = _backend(cohort, args.reuse_preflight.parent / "controls", args)
            result["reused_preflight_sha256"] = old_sha

        def qualify(task):
            instance = task.instance_id
            try:
                if (
                    previous is not None
                    and instance in old["controls"]
                    and old["bindings"].get(instance) == bindings[instance]
                ):
                    expected = old["controls"][instance]
                    prior_environment = previous.environment(instance, expected)
                    _control_outcome(previous.qualifications, instance, prior_environment)
                    shutil.copytree(
                        previous.qualifications / instance, qualification / instance, symlinks=True
                    )
                    environment = backend.environment(instance, expected)
                else:
                    environment = backend.qualify(instance)
                outcome = _control_outcome(qualification, instance, environment)
            except (RuntimeError, ValueError, OSError) as error:
                return (
                    task.instance_id,
                    None,
                    None,
                    {"type": type(error).__name__, "reason": str(error)},
                )
            return task.instance_id, digest(asdict(environment)), outcome, None

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            for instance, binding, outcome, error in pool.map(qualify, cohort.tasks):
                if error is not None:
                    result["failures"][instance] = error
                else:
                    result["controls"][instance] = binding
                    result["control_outcomes"][instance] = outcome
    result["status"] = (
        "passed"
        if set(result["controls"]) == set(bindings)
        else "controls_incomplete"
        if args.evaluate
        else "bindings_passed_controls_pending"
    )
    result["plan_sha256"] = environment_digest(result["schedule"], bindings, result["controls"])
    _write(args.output / "receipt.json", result)
    print(
        f"{result['status']}: {len(bindings)} task bindings, "
        f"{len(result['controls'])} evaluator controls"
    )
    return int(bool(result["failures"]))


def _control_outcome(qualification, instance_id, environment) -> dict:
    qualification_file = qualification / instance_id / "qualification.json"
    document = external._read(qualification_file, environment.controls_receipt_sha256)
    if document["reference_regression"] is not True:
        raise ValueError("reference did not pass the declared regression checks")
    return {
        key: document[key]
        for key in (
            "base_target",
            "baseline_regression",
            "reference_target",
            "reference_regression",
            "image_id",
            "base_tree_sha256",
        )
    }


def run(args) -> int:
    from .semantic_memory_matrix import run_matrix

    cohort = load_cohort(args.cohort)
    receipt = external._read(args.preflight_receipt, args.preflight_sha256)
    if (
        receipt.get("schema") != RECEIPT_SCHEMA
        or receipt.get("status") != "passed"
        or receipt.get("provider_calls") != 0
        or receipt.get("source_sha256") != _source_sha256()
        or receipt.get("schedule") != schedule(cohort)
        or receipt.get("failures")
    ):
        raise ValueError(
            "run needs the exact complete provider-free preflight for this code and cohort"
        )
    backend = _backend(cohort, args.preflight_receipt.parent / "controls", args)
    bindings = {task.instance_id: _binding(backend, task) for task in cohort.tasks}
    if (
        bindings != receipt["bindings"]
        or set(receipt["controls"]) != set(bindings)
        or receipt["plan_sha256"]
        != environment_digest(receipt["schedule"], bindings, receipt["controls"])
    ):
        raise ValueError("evaluator bindings or preflight control plan changed")
    environments = {task: backend.environment(task, receipt["controls"][task]) for task in bindings}
    outcomes = {
        task: _control_outcome(backend.qualifications, task, environment)
        for task, environment in environments.items()
    }
    if receipt.get("control_outcomes") != outcomes:
        raise ValueError("reference test outcomes differ from preflight")
    run_matrix(cohort, backend, environments, _codec(), args.output)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("preflight")
    execute = commands.add_parser("run")
    for command in (prepare, execute):
        for option in ("cohort", "targets-parquet", "sources-parquet", "output"):
            command.add_argument(f"--{option}", required=True, type=Path)
    prepare.add_argument(
        "--evaluate", action="store_true", help="run isolated base/reference Docker controls"
    )
    prepare.add_argument("--workers", type=int, choices=range(1, 5), default=1)
    prepare.add_argument(
        "--reuse-preflight", type=Path, help="reuse intact, matching evaluator controls"
    )
    execute.add_argument("--preflight-receipt", required=True, type=Path)
    execute.add_argument("--preflight-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        return preflight(args) if args.command == "preflight" else run(args)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
