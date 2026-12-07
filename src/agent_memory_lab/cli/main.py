"""Parse CLI commands; formal benchmark execution is an explicit fail-closed seam."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import stat
import sys
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import TextIO

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.cli.build_application import (
    FormalRuntimeBindings,
    admit_and_build_application,
    build_formal_runtime_declaration,
    load_formal_runtime_bindings,
)
from agent_memory_lab.cli.formal_execution_status import (
    render_formal_benchmark_status,
    resolve_formal_benchmark_status_path,
)
from agent_memory_lab.experiment_orchestrator.execute_experiment import (
    FormalExperimentPauseBlockedExecutionResult,
    FormalExperimentPausedExecutionResult,
)
from agent_memory_lab.experiment_orchestrator.execute_run import FormalRunExecutionError
from agent_memory_lab.experiment_orchestrator.experiment_status import (
    load_experiment_execution_status,
    read_rooted_experiment_execution_status,
    read_rooted_resume_authorization_request_bytes,
)
from agent_memory_lab.experiment_orchestrator.manifest import (
    build_experiment_manifest,
    decode_experiment_manifest,
    encode_experiment_manifest,
    load_experiment_manifest,
    write_experiment_manifest,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import (
    PlannedExperiment,
    plan_experiment,
)
from agent_memory_lab.metrics.scoring import score_experiment
from agent_memory_lab.models.experiment import (
    ExperimentManifest,
    FormalExecutionLaneProtocol,
)
from agent_memory_lab.models.experiment_execution import ExperimentPauseBlocked
from agent_memory_lab.models.metrics import ExperimentScore
from agent_memory_lab.reports.json_report import render_json_report
from agent_memory_lab.reports.markdown import render_markdown_report
from agent_memory_lab.repository_scenario.executable_validation import (
    validate_repository_scenario_with_local_docker,
)
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from agent_memory_lab.run_records.candidate_evidence import (
    load_sealed_attempt_candidate_evidence,
    replay_candidate_evidence,
)
from agent_memory_lab.run_records.source_seal import verify_run_record_source
from agent_memory_lab.run_records.summary import (
    benchmark_run_summary_semantic_sha256,
    load_benchmark_run_summary,
)

_MAX_EXPERIMENT_MANIFEST_BYTES = 64 * 1024 * 1024


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
    scenario_execution_validator: Callable[..., None] = (
        validate_repository_scenario_with_local_docker
    ),
    formal_runtime_loader: Callable[[PlannedExperiment], FormalRuntimeBindings] | None = None,
) -> int:
    parser = _build_parser()
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "validate-suite":
            return _validate_suite(arguments, stdout, scenario_execution_validator)
        if arguments.command == "validate-scenario":
            return _validate_scenario(arguments, stdout, scenario_execution_validator)
        if arguments.command == "plan":
            return _plan(arguments, stdout, formal_runtime_loader)
        if arguments.command == "score":
            score = _load_score(arguments)
            stdout.write(render_json_report(score))
            return 0
        if arguments.command == "report":
            score = _load_score(arguments)
            renderer = render_json_report if arguments.format == "json" else render_markdown_report
            stdout.write(renderer(score))
            return 0
        if arguments.command == "status":
            return _status(arguments, stdout)
        if arguments.command == "run":
            return _run(arguments, stdout, formal_runtime_loader)
        if arguments.command == "resume":
            return _resume(arguments, stdout, formal_runtime_loader)
        if arguments.command == "replay-attempt":
            return _replay_attempt(arguments, stdout)
        if arguments.command == "memory-probe":
            from agent_memory_lab.experiment_orchestrator.memory_probe_cli import handle_memory_probe
            return handle_memory_probe(arguments, stdout=stdout)
        if arguments.command == "learning-closed-loop":
            return _run_learning_closed_loop(arguments, stdout)
    except (OSError, ValueError, FormalRunExecutionError) as error:
        stderr.write(f"error: {error}\n")
        return 2
    raise AssertionError(f"unsupported command: {arguments.command}")


def entrypoint() -> None:
    raise SystemExit(main())


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memorylab",
        description="Plan, validate, execute, score, and report Agent Memory Lab experiments.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    from agent_memory_lab.experiment_orchestrator.memory_probe_cli import add_memory_probe_parser
    add_memory_probe_parser(commands)

    validate_suite = commands.add_parser(
        "validate-suite",
        help="validate a suite and every hash-pinned scenario bundle",
    )
    validate_suite.add_argument("--suite", type=Path, required=True)
    validate_suite.add_argument("--scenario-store", type=Path, required=True)
    validate_suite.add_argument("--evaluator-image")
    validate_suite.add_argument(
        "--structural-only",
        action="store_true",
        help="skip execution and report the executable baseline as unverified",
    )

    validate_scenario = commands.add_parser(
        "validate-scenario",
        help="validate one RepositoryScenario bundle",
    )
    validate_scenario.add_argument("--scenario-root", type=Path, required=True)
    validate_scenario.add_argument("--suite", type=Path)
    validate_scenario.add_argument("--evaluator-image")
    validate_scenario.add_argument(
        "--structural-only",
        action="store_true",
        help="skip execution and report the executable baseline as unverified",
    )

    plan = commands.add_parser(
        "plan",
        help="resolve and display an execution-neutral experiment plan",
    )
    plan.add_argument("--plan", type=Path, required=True)
    plan.add_argument("--suite", type=Path, required=True)
    plan.add_argument("--scenario-store", type=Path, required=True)
    plan.add_argument(
        "--output-manifest",
        type=Path,
        help="exclusively create the resolved ExperimentManifest JSON",
    )
    plan.add_argument(
        "--bind-production-runtime",
        action="store_true",
        help="bind the repo-owned exact production runtime lock into the manifest",
    )

    score = commands.add_parser(
        "score",
        help="validate sealed run summaries and emit a JSON score",
    )
    _add_score_inputs(score)

    report = commands.add_parser(
        "report",
        help="render a score from sealed run summaries",
    )
    _add_score_inputs(report)
    report.add_argument("--format", choices=("json", "markdown"), required=True)

    run = commands.add_parser(
        "run",
        help="execute one exactly authorized formal benchmark execution",
        description="Execute one exactly authorized formal benchmark execution.",
    )
    run.add_argument("--experiment-manifest", type=Path, required=True)
    run.add_argument("--plan", type=Path)
    run.add_argument("--suite", type=Path)
    run.add_argument("--scenario-store", type=Path)
    run.add_argument("--artifact-root", type=Path)
    run.add_argument(
        "--authorize-exact-manifest-sha256",
        help=(
            "fresh current-invocation authorization bound to the exact bytes of "
            "--experiment-manifest"
        ),
    )

    resume = commands.add_parser(
        "resume",
        help="resume an exactly bound paused formal benchmark execution",
        description=(
            "Resume an exactly bound paused formal benchmark execution without "
            "replaying completed BenchmarkRuns."
        ),
    )
    resume.add_argument("--artifact-root", type=Path, required=True)
    resume.add_argument("--paused-status", type=Path, required=True)
    resume.add_argument("--resume-authorization-request", type=Path, required=True)
    resume.add_argument("--plan", type=Path, required=True)
    resume.add_argument("--suite", type=Path, required=True)
    resume.add_argument("--scenario-store", type=Path, required=True)
    resume.add_argument(
        "--authorize-exact-resume-request-sha256",
        required=True,
        help=(
            "fresh one-shot authorization bound to the exact bytes of "
            "--resume-authorization-request; an old manifest authorization is invalid"
        ),
    )

    status = commands.add_parser(
        "status",
        help="show validated formal benchmark execution status",
        description="Show validated formal benchmark execution status.",
    )
    status_source = status.add_mutually_exclusive_group(required=True)
    status_source.add_argument(
        "--artifact-root",
        type=Path,
        help="formal benchmark execution artifact root",
    )
    status_source.add_argument(
        "--status-path",
        type=Path,
        help="explicit completed, paused, or pause-blocked typed status artifact",
    )
    status.add_argument("--format", choices=("json", "text"), default="text")

    replay = commands.add_parser(
        "replay-attempt",
        help="reconstruct one candidate from sealed private Attempt evidence",
    )
    replay.add_argument("--run-summary", type=Path, required=True)
    replay.add_argument("--run-record-file", type=Path, required=True)
    replay.add_argument("--task-position", type=int, required=True)
    replay.add_argument("--attempt-number", type=int, required=True)
    replay.add_argument("--output", type=Path, required=True)

    learning = commands.add_parser(
        "learning-closed-loop",
        help="run one bounded learning-v1 closed-loop production cycle",
        description=(
            "Run one exact probe, manifest, and production-dispatch cycle under "
            "a previously authorized standing learning-v1 scope."
        ),
    )
    learning.add_argument("--authorization", type=Path, required=True)
    learning.add_argument(
        "--authorize-exact-closed-loop-sha256",
        required=True,
        help="one standing authorization bound to the exact contract bytes",
    )
    learning.add_argument("--journal-root", type=Path, required=True)
    learning.add_argument("--artifact-cycle-root", type=Path, required=True)
    learning.add_argument("--private-cycle-root", type=Path, required=True)
    return parser


def _run_learning_closed_loop(arguments, stdout: TextIO) -> int:
    from agent_memory_lab.experiment_orchestrator.learning_closed_loop_application import (
        run_learning_closed_loop_production_cycle,
    )

    authorization_path = arguments.authorization
    if (
        not isinstance(authorization_path, Path)
        or authorization_path.is_symlink()
        or not authorization_path.is_file()
    ):
        raise ValueError("closed-loop authorization path is unavailable")
    authorization_bytes = authorization_path.read_bytes()
    if not authorization_bytes or len(authorization_bytes) > 1024 * 1024:
        raise ValueError("closed-loop authorization bytes are invalid")
    outcome = run_learning_closed_loop_production_cycle(
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=(
            arguments.authorize_exact_closed_loop_sha256
        ),
        journal_root=Path(os.path.abspath(os.fspath(arguments.journal_root))),
        artifact_cycle_root=Path(
            os.path.abspath(os.fspath(arguments.artifact_cycle_root))
        ),
        private_cycle_root=Path(
            os.path.abspath(os.fspath(arguments.private_cycle_root))
        ),
    )
    event = outcome.terminal_event
    stdout.write(
        json.dumps(
            {
                "stage": event.stage.value,
                "cycle_ordinal": event.cycle_ordinal,
                "production_manifest_sha256": (
                    event.production_manifest_sha256
                ),
                "run_counts": {
                    "planned": event.planned_run_count,
                    "started": event.started_run_count,
                    "finished": event.finished_run_count,
                    "partial": event.partial_run_count,
                    "not_started": event.not_started_run_count,
                },
                "typed_stop_reasons": list(event.typed_stop_reasons),
                "formal_score_allowed": False,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )
    return 0


def _add_score_inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--experiment-manifest", type=Path, required=True)
    parser.add_argument(
        "--run-summary",
        type=Path,
        action="append",
        required=True,
        help="sealed BenchmarkRun summary JSON; repeat once per scheduled run",
    )
    parser.add_argument(
        "--run-record-file",
        type=Path,
        action="append",
        required=True,
        help="bound records.jsonl source; repeat in the same order as --run-summary",
    )


def _validate_suite(
    arguments: argparse.Namespace,
    stdout: TextIO,
    scenario_execution_validator: Callable[..., None],
) -> int:
    expanded = expand_benchmark_suite(arguments.suite, arguments.scenario_store)
    _require_validation_mode(arguments)
    if arguments.structural_only:
        stdout.write(
            f"Structural BenchmarkSuite checks passed: "
            f"{expanded.suite.suite_id}@{expanded.suite.version}\n"
            f"Structural scenario bundles: {len(expanded.repository_scenarios)}\n"
            "Structural only: executable baseline UNVERIFIED\n"
        )
        return 0

    policies = resolve_suite_policies(expanded.suite)
    for scenario in expanded.repository_scenarios:
        scenario_execution_validator(
            scenario=scenario,
            policies=policies,
            evaluator_image=arguments.evaluator_image,
        )
    stdout.write(
        f"Executable BenchmarkSuite validation passed: "
        f"{expanded.suite.suite_id}@{expanded.suite.version}\n"
        f"Verified executable scenario baselines: {len(expanded.repository_scenarios)}\n"
    )
    return 0


def _validate_scenario(
    arguments: argparse.Namespace,
    stdout: TextIO,
    scenario_execution_validator: Callable[..., None],
) -> int:
    _require_validation_mode(arguments, suite_required=True)
    if arguments.structural_only:
        scenario = load_repository_scenario(arguments.scenario_root)
        stdout.write(
            f"Structural RepositoryScenario checks passed: "
            f"{scenario.scenario_id}@{scenario.version}\n"
            f"CodingTasks: {len(scenario.coding_tasks)}\n"
            f"Authoritative guards: {len(scenario.authoritative_guards)}\n"
            "Structural only: executable baseline UNVERIFIED\n"
        )
        return 0

    scenario_root = arguments.scenario_root.resolve()
    expanded = expand_benchmark_suite(
        arguments.suite,
        scenario_root.parent,
        selected_scenario_ids=(scenario_root.name,),
    )
    scenario = expanded.repository_scenarios[0]
    if scenario.bundle_root != scenario_root:
        raise ValueError("expanded suite member does not match --scenario-root")
    scenario_execution_validator(
        scenario=scenario,
        policies=resolve_suite_policies(expanded.suite),
        evaluator_image=arguments.evaluator_image,
    )
    stdout.write(
        f"Executable RepositoryScenario validation passed: "
        f"{scenario.scenario_id}@{scenario.version}\n"
        "Suite membership/hash: verified\n"
        f"CodingTasks: {len(scenario.coding_tasks)}\n"
        f"Authoritative guards: {len(scenario.authoritative_guards)}\n"
    )
    return 0


def _require_validation_mode(
    arguments: argparse.Namespace,
    *,
    suite_required: bool = False,
) -> None:
    if arguments.structural_only:
        if arguments.evaluator_image is not None:
            raise ValueError("--structural-only cannot be combined with --evaluator-image")
        return
    if arguments.evaluator_image is None:
        raise ValueError("--evaluator-image is required unless --structural-only is explicit")
    if suite_required and arguments.suite is None:
        raise ValueError("--suite is required for executable scenario validation")


def _plan(
    arguments: argparse.Namespace,
    stdout: TextIO,
    formal_runtime_loader: Callable[[PlannedExperiment], FormalRuntimeBindings] | None,
) -> int:
    planned = plan_experiment(
        plan_manifest_path=arguments.plan,
        suite_manifest_path=arguments.suite,
        scenario_store=arguments.scenario_store,
    )
    if arguments.bind_production_runtime and arguments.output_manifest is None:
        raise ValueError("--bind-production-runtime requires --output-manifest")
    runtime_declaration = None
    should_load_runtime = formal_runtime_loader is not None
    if arguments.bind_production_runtime:
        if formal_runtime_loader is not None:
            raise ValueError(
                "--bind-production-runtime cannot be combined with an injected runtime loader"
            )
        should_load_runtime = True
    if arguments.output_manifest is not None and should_load_runtime:
        runtime_bindings = load_formal_runtime_bindings(
            planned,
            runtime_loader=formal_runtime_loader,
        )
        if type(runtime_bindings) is not FormalRuntimeBindings:
            raise ValueError("formal runtime loader did not provide complete FormalRuntimeBindings")
        runtime_declaration = build_formal_runtime_declaration(
            planned,
            runtime_bindings,
        )
    manifest = build_experiment_manifest(
        planned,
        runtime_declaration=runtime_declaration,
    )
    if arguments.output_manifest is not None:
        write_experiment_manifest(manifest, arguments.output_manifest)
    stdout.write(
        _render_plan(
            planned,
            execution_lane_protocol=manifest.execution_lane_protocol,
        )
    )
    return 0


def _run(
    arguments: argparse.Namespace,
    stdout: TextIO,
    formal_runtime_loader: Callable[[PlannedExperiment], FormalRuntimeBindings] | None,
) -> int:
    manifest, manifest_sha256 = _load_stable_experiment_manifest(arguments.experiment_manifest)
    authorization = arguments.authorize_exact_manifest_sha256
    if authorization is None:
        raise ValueError(
            "Formal benchmark execution did not start any BenchmarkRun: a fresh explicit "
            "formal benchmark execution authorization is required via "
            "--authorize-exact-manifest-sha256"
        )

    if not _is_sha256(authorization) or not hmac.compare_digest(
        authorization,
        manifest_sha256,
    ):
        raise ValueError(
            "formal benchmark execution authorization does not match the exact "
            "experiment manifest; "
            "did not start any BenchmarkRun"
        )

    plan_path = _required_run_path(arguments.plan, "--plan")
    suite_path = _required_run_path(arguments.suite, "--suite")
    scenario_store = _required_run_path(arguments.scenario_store, "--scenario-store")
    artifact_root = _required_run_path(arguments.artifact_root, "--artifact-root")
    if artifact_root.exists():
        raise ValueError("--artifact-root must not already exist")

    planned = plan_experiment(
        plan_manifest_path=plan_path,
        suite_manifest_path=suite_path,
        scenario_store=scenario_store,
    )
    if (
        build_experiment_manifest(
            planned,
            runtime_declaration=manifest.runtime_declaration,
        )
        != manifest
    ):
        raise ValueError(
            "experiment manifest does not exactly match the frozen plan, suite, scenarios, "
            "policies, and schedule; did not start any BenchmarkRun"
        )
    if manifest.runtime_declaration is None:
        raise ValueError(
            "authorized experiment manifest does not bind a formal runtime; "
            "did not start any BenchmarkRun"
        )
    runtime_bindings = load_formal_runtime_bindings(
        planned,
        runtime_loader=formal_runtime_loader,
    )
    if type(runtime_bindings) is not FormalRuntimeBindings:
        raise ValueError(
            "formal runtime loader did not provide complete FormalRuntimeBindings; "
            "did not start any BenchmarkRun"
        )

    result = admit_and_build_application(
        planned_experiment=planned,
        authorized_runtime_declaration=manifest.runtime_declaration,
        artifact_root=artifact_root,
        runtime_bindings=runtime_bindings,
    ).execute()
    _write_formal_execution_result(stdout, result, artifact_root)
    return 0


def _resume(
    arguments: argparse.Namespace,
    stdout: TextIO,
    formal_runtime_loader: Callable[[PlannedExperiment], FormalRuntimeBindings] | None,
) -> int:
    artifact_root = arguments.artifact_root.resolve()
    if not artifact_root.is_dir():
        raise ValueError("--artifact-root must be an existing paused artifact root")
    (
        paused_status_path,
        request_path,
        status_relative_path,
        request_relative_path,
    ) = _require_cli_resume_artifact_paths(
        artifact_root=artifact_root,
        paused_status_path=arguments.paused_status,
        resume_authorization_request_path=arguments.resume_authorization_request,
    )
    request_bytes, _request_identity = read_rooted_resume_authorization_request_bytes(
        artifact_root,
        request_relative_path,
    )
    authorization = arguments.authorize_exact_resume_request_sha256
    request_sha256 = hashlib.sha256(request_bytes).hexdigest()
    if not _is_sha256(authorization) or not hmac.compare_digest(
        authorization,
        request_sha256,
    ):
        raise ValueError(
            "formal benchmark resume authorization does not match the exact resume "
            "request; an old manifest authorization cannot be reused; did not start "
            "any BenchmarkRun"
        )
    status, _status_bytes, _status_identity = read_rooted_experiment_execution_status(
        artifact_root,
        status_relative_path,
    )
    if type(status) is ExperimentPauseBlocked:
        raise ValueError(
            "pause-blocked formal benchmark execution cannot be resumed; "
            "did not start any BenchmarkRun"
        )

    manifest_path = artifact_root / "experiment-manifest.json"
    manifest, _manifest_sha256 = _load_stable_experiment_manifest(manifest_path)
    planned = plan_experiment(
        plan_manifest_path=arguments.plan.resolve(),
        suite_manifest_path=arguments.suite.resolve(),
        scenario_store=arguments.scenario_store.resolve(),
    )
    if (
        build_experiment_manifest(
            planned,
            runtime_declaration=manifest.runtime_declaration,
        )
        != manifest
    ):
        raise ValueError(
            "original manifest drifted from the frozen plan, suite, scenarios, "
            "policies, or schedule; did not start any BenchmarkRun"
        )
    if manifest.runtime_declaration is None:
        raise ValueError(
            "original manifest does not bind a formal runtime; did not start any " "BenchmarkRun"
        )
    runtime_bindings = load_formal_runtime_bindings(
        planned,
        runtime_loader=formal_runtime_loader,
    )
    if type(runtime_bindings) is not FormalRuntimeBindings:
        raise ValueError(
            "formal runtime loader did not provide complete FormalRuntimeBindings; "
            "did not start any BenchmarkRun"
        )
    application = admit_and_build_application(
        planned_experiment=planned,
        authorized_runtime_declaration=manifest.runtime_declaration,
        artifact_root=artifact_root,
        runtime_bindings=runtime_bindings,
    )
    result = application.resume(
        paused_status_path=paused_status_path,
        resume_authorization_request_path=request_path,
        exact_resume_authorization_sha256=authorization,
    )
    _write_formal_execution_result(stdout, result, artifact_root)
    return 0


def _require_cli_resume_artifact_paths(
    *,
    artifact_root: Path,
    paused_status_path: Path,
    resume_authorization_request_path: Path,
) -> tuple[Path, Path, PurePosixPath, PurePosixPath]:
    root = Path(os.path.abspath(os.fspath(artifact_root)))
    status_path = Path(os.path.abspath(os.fspath(paused_status_path)))
    request_path = Path(os.path.abspath(os.fspath(resume_authorization_request_path)))
    status_parent = root / "formal-benchmark-execution" / "status"
    request_parent = root / "formal-benchmark-execution" / "resume-authorization-request"
    epoch_pattern = re.compile(r"epoch-[1-9][0-9]*\.json")
    if (
        status_path.parent != status_parent
        or request_path.parent != request_parent
        or epoch_pattern.fullmatch(status_path.name) is None
        or request_path.name != status_path.name
    ):
        raise ValueError(
            "resume artifacts must be the matching canonical pause epoch; "
            "did not start any BenchmarkRun"
        )
    status_relative = PurePosixPath(
        "formal-benchmark-execution",
        "status",
        status_path.name,
    )
    request_relative = PurePosixPath(
        "formal-benchmark-execution",
        "resume-authorization-request",
        request_path.name,
    )
    return status_path, request_path, status_relative, request_relative


def _write_formal_execution_result(
    stdout: TextIO,
    result: object,
    artifact_root: Path,
) -> None:
    if isinstance(result, FormalExperimentPauseBlockedExecutionResult):
        status = result.status
        not_started_count = sum(len(suffix.run_ids) for suffix in status.not_started_by_lane)
        stdout.write(
            "Formal benchmark execution pause blocked\n"
            f"Trigger BenchmarkRun: {status.trigger_run_id}\n"
            f"Completed BenchmarkRuns: {len(status.completed_run_ids)}\n"
            f"Neutral paused BenchmarkRuns: {len(status.paused_runs)}\n"
            f"Blocked partial BenchmarkRuns: {len(status.blocked_runs)}\n"
            "Worker-exited unsealed BenchmarkRuns: "
            f"{len(status.worker_exited_unsealed_runs)}\n"
            "Non-resumable completed BenchmarkRuns: "
            f"{len(status.non_resumable_completed_run_ids)}\n"
            f"NotStarted BenchmarkRuns: {not_started_count}\n"
            "Resume: NOT PERMITTED\n"
            "Formal score: NOT GENERATED\n"
            f"Status: {result.status_path}\n"
            f"Artifacts: {artifact_root}\n"
        )
        return
    if isinstance(result, FormalExperimentPausedExecutionResult):
        not_started_count = sum(len(suffix.run_ids) for suffix in result.status.not_started_by_lane)
        stdout.write(
            "Formal benchmark execution paused\n"
            f"Trigger BenchmarkRun: {result.status.trigger_run_id}\n"
            f"Completed BenchmarkRuns: {len(result.status.completed_run_ids)}\n"
            f"Neutral paused BenchmarkRuns: {len(result.status.paused_runs)}\n"
            f"NotStarted BenchmarkRuns: {not_started_count}\n"
            "Formal score: NOT GENERATED\n"
            f"Status: {result.status_path}\n"
            f"Resume authorization request: "
            f"{result.resume_authorization_request_path}\n"
            f"Artifacts: {artifact_root}\n"
        )
        return
    runs = getattr(result, "runs", None)
    if type(runs) is not tuple:
        raise TypeError("formal benchmark execution returned an invalid result")
    stdout.write(
        f"Formal benchmark execution completed: {len(runs)} BenchmarkRuns\n"
        f"Artifacts: {artifact_root}\n"
    )


def _status(arguments: argparse.Namespace, stdout: TextIO) -> int:
    status_path = arguments.status_path
    if status_path is None:
        status_path = resolve_formal_benchmark_status_path(arguments.artifact_root)
    status = load_experiment_execution_status(status_path)
    stdout.write(render_formal_benchmark_status(status, arguments.format))
    return 0


def _load_stable_experiment_manifest(path: Path) -> tuple[ExperimentManifest, str]:
    encoded = _read_stable_experiment_manifest_bytes(path)
    manifest = decode_experiment_manifest(encoded)
    if encoded != encode_experiment_manifest(manifest):
        raise ValueError(
            "formal benchmark execution manifest bytes are not canonical; "
            "did not start any BenchmarkRun"
        )
    return manifest, hashlib.sha256(encoded).hexdigest()


def _read_stable_experiment_manifest_bytes(path: Path) -> bytes:
    """Read one bounded regular-file snapshot without following its final entry."""

    if not isinstance(path, Path):
        raise TypeError("formal benchmark execution manifest path must be a Path")
    no_follow = getattr(os, "O_NOFOLLOW", None)
    nonblocking = getattr(os, "O_NONBLOCK", None)
    if no_follow is None or nonblocking is None:
        raise ValueError("formal benchmark execution manifest loading requires safe open flags")
    descriptor: int | None = None
    try:
        before = path.lstat()
        if stat.S_ISLNK(before.st_mode):
            raise ValueError("formal benchmark execution manifest must not be a symbolic link")
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("formal benchmark execution manifest must be a regular file")
        before_identity = _manifest_file_identity(before)
        _validate_manifest_byte_count(before.st_size)
        descriptor = os.open(
            path,
            os.O_RDONLY | no_follow | nonblocking | getattr(os, "O_CLOEXEC", 0),
        )
        if _manifest_file_identity(os.fstat(descriptor)) != before_identity:
            raise ValueError("formal benchmark execution manifest identity changed while opening")
        encoded = _read_bounded_manifest_descriptor(descriptor)
        after_descriptor = _manifest_file_identity(os.fstat(descriptor))
        after_path = _manifest_file_identity(path.lstat())
        if (
            after_descriptor != before_identity
            or after_path != before_identity
            or len(encoded) != before.st_size
        ):
            raise ValueError("formal benchmark execution manifest identity changed during read")
        return encoded
    except ValueError:
        raise
    except OSError as error:
        raise ValueError(
            "formal benchmark execution manifest could not be read as a stable regular file"
        ) from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _validate_manifest_byte_count(byte_count: int) -> None:
    if not 0 < byte_count <= _MAX_EXPERIMENT_MANIFEST_BYTES:
        raise ValueError(
            "formal benchmark execution manifest bytes must be non-empty and bounded to 64 MiB"
        )


def _read_bounded_manifest_descriptor(descriptor: int) -> bytes:
    chunks: list[bytes] = []
    observed = 0
    while True:
        remaining = _MAX_EXPERIMENT_MANIFEST_BYTES + 1 - observed
        chunk = os.read(descriptor, min(1024 * 1024, remaining))
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        observed += len(chunk)
        if observed > _MAX_EXPERIMENT_MANIFEST_BYTES:
            _validate_manifest_byte_count(observed)


def _manifest_file_identity(metadata: os.stat_result) -> tuple[int, ...]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        stat.S_IFMT(metadata.st_mode),
        stat.S_IMODE(metadata.st_mode),
        metadata.st_uid,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _replay_attempt(arguments: argparse.Namespace, stdout: TextIO) -> int:
    summary = load_benchmark_run_summary(arguments.run_summary)
    sealed, summary_semantic_sha256 = load_sealed_attempt_candidate_evidence(
        run_record_file=arguments.run_record_file,
        expected_source_seal=summary.record_source_seal,
        task_position=arguments.task_position,
        attempt_number=arguments.attempt_number,
    )
    if not hmac.compare_digest(
        summary_semantic_sha256,
        benchmark_run_summary_semantic_sha256(summary),
    ):
        raise ValueError("run summary does not match the terminal records commitment")
    replay = replay_candidate_evidence(
        evidence_root=arguments.run_record_file.parent,
        evidence=sealed.evidence,
        previous_evidence=sealed.previous_evidence,
        destination=arguments.output,
    )
    stdout.write(
        json.dumps(
            {
                "attempt_delta_verified": replay.attempt_delta_verified,
                "attempt_number": replay.attempt_number,
                "evaluator_snapshot_tree_sha256": (replay.evaluator_snapshot_tree_sha256),
                "record_source_verified": True,
                "recorded_correctness": sealed.recorded_correctness,
                "recorded_evaluation_available": (sealed.recorded_correctness is not None),
                "recorded_test_outcome_counts": dict(sealed.recorded_test_outcome_counts),
                "task_cumulative_verified": replay.task_cumulative_verified,
                "task_position": replay.task_position,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )
    return 0


def _required_run_path(value: Path | None, option: str) -> Path:
    if value is None:
        raise ValueError(f"{option} is required for formal benchmark execution")
    return value.resolve()


def _is_sha256(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        bytes.fromhex(value)
    except ValueError:
        return False
    return True


def _render_plan(
    planned: PlannedExperiment,
    *,
    execution_lane_protocol: FormalExecutionLaneProtocol | None = None,
) -> str:
    attempt = planned.resolved_policies.attempt_policy
    phase = planned.resolved_policies.phase_deadline_policy
    runtime_bound = execution_lane_protocol is not None
    lines = [
        f"Plan: {planned.plan.plan_id}",
        f"Suite: {planned.plan.suite_id}@{planned.plan.suite_version}",
        f"Policy source: {planned.resolved_policies.source.value}",
        f"Canonical: {_yes_no(planned.resolved_policies.canonical)}",
        f"Comparative: {_yes_no(planned.schedule.comparative)}",
        ("Suite coverage: " f"{'subset' if planned.expanded_suite.is_subset else 'full'}"),
        ("Formal runtime binding: " + ("bound" if runtime_bound else "unbound (not executable)")),
        f"Resolved BenchmarkRuns: {planned.resolved_run_count}",
    ]
    if execution_lane_protocol is not None:
        lines.extend(
            [
                (
                    "Formal benchmark execution dispatch: "
                    f"{execution_lane_protocol.dispatch_policy.value}"
                ),
                (
                    "Maximum concurrent BenchmarkRuns: "
                    f"{execution_lane_protocol.max_concurrent_benchmark_runs}"
                ),
                (
                    "Maximum concurrent BenchmarkRuns per lane: "
                    f"{execution_lane_protocol.max_concurrent_per_lane}"
                ),
                (
                    "Strict serial per provider: "
                    f"{_yes_no(execution_lane_protocol.strict_serial_per_provider)}"
                ),
                "Formal benchmark execution lanes:",
            ]
        )
        for lane in execution_lane_protocol.lanes:
            lines.extend(
                [
                    (
                        f"  {lane.lane_ordinal}. {lane.lane_id} "
                        f"provider={lane.provider_id} agent={lane.coding_agent_id}"
                    ),
                    "     FIFO: " + " -> ".join(lane.ordered_run_ids),
                ]
            )
    lines.extend(
        [
            f"Maximum Attempts per CodingTask: {attempt.max_attempts_per_coding_task}",
            f"Agent phase deadline: {attempt.agent_phase_timeout_seconds} seconds",
            (
                "Agent close-barrier deadline (independent clock): "
                f"{phase.agent_phase_close_timeout_seconds} seconds"
            ),
            f"Memory setup deadline: {phase.memory_setup_timeout_seconds} seconds",
            (
                "Evaluation invocation deadline: "
                f"{phase.evaluation_invocation_timeout_seconds} seconds"
            ),
            f"Evaluation phase deadline: {phase.evaluation_phase_timeout_seconds} seconds",
            ("Evaluation overhead margin: " f"{phase.evaluation_overhead_margin_seconds} seconds"),
            f"Finalization deadline: {phase.finalization_timeout_seconds} seconds",
            f"Memory cleanup deadline: {phase.memory_cleanup_timeout_seconds} seconds",
            f"Environment close deadline: {phase.environment_close_timeout_seconds} seconds",
            "Execution order:",
        ]
    )
    lines.extend(
        (
            f"  {run.planned_ordinal}. {run.run_id} "
            f"block={run.block_id} agent={run.coding_agent_id} "
            f"scenario={run.scenario_id} variant={run.variant_id} "
            f"repetition={run.repetition}"
        )
        for run in planned.schedule.runs
    )
    lines.extend(
        [
            ("Estimated maximum duration: " f"{planned.estimated_max_duration_seconds} seconds"),
            "PLAN ONLY: no BenchmarkRun was started.",
            (
                "Formal benchmark execution requires a fresh explicit authorization; "
                "tests or this plan do not grant it."
            ),
        ]
    )
    return "\n".join(lines) + "\n"


def _load_score(arguments: argparse.Namespace) -> ExperimentScore:
    manifest = load_experiment_manifest(arguments.experiment_manifest)
    if len(arguments.run_summary) != len(arguments.run_record_file):
        raise ValueError(
            "--run-summary and --run-record-file must be repeated the same number of times"
        )
    summaries = []
    for summary_path, record_path in zip(
        arguments.run_summary,
        arguments.run_record_file,
        strict=True,
    ):
        summary = load_benchmark_run_summary(summary_path)
        verified_source = verify_run_record_source(
            record_path,
            summary.record_source_seal,
        )
        summary_digest = benchmark_run_summary_semantic_sha256(summary)
        if not hmac.compare_digest(
            summary_digest,
            verified_source.summary_commitment.summary_semantic_sha256,
        ):
            raise ValueError(
                "run summary semantic SHA-256 does not match its terminal records commitment"
            )
        summaries.append(summary)
    return score_experiment(manifest, tuple(summaries))


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"
