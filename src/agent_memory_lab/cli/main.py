"""Parse CLI commands; formal execution remains an explicit, fail-closed seam."""

from __future__ import annotations

import argparse
import hmac
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TextIO

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.experiment_orchestrator.manifest import (
    build_experiment_manifest,
    load_experiment_manifest,
    write_experiment_manifest,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import (
    PlannedExperiment,
    plan_experiment,
)
from agent_memory_lab.metrics.scoring import score_experiment
from agent_memory_lab.models.metrics import ExperimentScore
from agent_memory_lab.reports.json_report import render_json_report
from agent_memory_lab.reports.markdown import render_markdown_report
from agent_memory_lab.repository_scenario.executable_validation import (
    validate_repository_scenario_with_local_docker,
)
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from agent_memory_lab.run_records.source_seal import verify_run_record_source
from agent_memory_lab.run_records.summary import (
    benchmark_run_summary_semantic_sha256,
    load_benchmark_run_summary,
)


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
    scenario_execution_validator: Callable[..., None] = (
        validate_repository_scenario_with_local_docker
    ),
) -> int:
    parser = _build_parser()
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "validate-suite":
            return _validate_suite(arguments, stdout, scenario_execution_validator)
        if arguments.command == "validate-scenario":
            return _validate_scenario(arguments, stdout, scenario_execution_validator)
        if arguments.command == "plan":
            return _plan(arguments, stdout)
        if arguments.command == "score":
            score = _load_score(arguments)
            stdout.write(render_json_report(score))
            return 0
        if arguments.command == "report":
            score = _load_score(arguments)
            renderer = render_json_report if arguments.format == "json" else render_markdown_report
            stdout.write(renderer(score))
            return 0
        if arguments.command == "run":
            load_experiment_manifest(arguments.experiment_manifest)
            stderr.write(
                "Formal execution is not composed in this scaffold; this command did not "
                "start any BenchmarkRun. Starting formal execution later requires fresh "
                "explicit formal-execution authorization.\n"
            )
            return 2
    except (OSError, ValueError) as error:
        stderr.write(f"error: {error}\n")
        return 2
    raise AssertionError(f"unsupported command: {arguments.command}")


def entrypoint() -> None:
    raise SystemExit(main())


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="memorylab",
        description="Plan, validate, score, and report Agent Memory Lab experiments.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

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
        help="formal execution action (fails closed until execution is composed)",
    )
    run.add_argument("--experiment-manifest", type=Path, required=True)
    return parser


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


def _plan(arguments: argparse.Namespace, stdout: TextIO) -> int:
    planned = plan_experiment(
        plan_manifest_path=arguments.plan,
        suite_manifest_path=arguments.suite,
        scenario_store=arguments.scenario_store,
    )
    manifest = build_experiment_manifest(planned)
    if arguments.output_manifest is not None:
        write_experiment_manifest(manifest, arguments.output_manifest)
    stdout.write(_render_plan(planned))
    return 0


def _render_plan(planned: PlannedExperiment) -> str:
    attempt = planned.resolved_policies.attempt_policy
    phase = planned.resolved_policies.phase_deadline_policy
    lines = [
        f"Plan: {planned.plan.plan_id}",
        f"Suite: {planned.plan.suite_id}@{planned.plan.suite_version}",
        f"Policy source: {planned.resolved_policies.source.value}",
        f"Canonical: {_yes_no(planned.resolved_policies.canonical)}",
        f"Comparative: {_yes_no(planned.schedule.comparative)}",
        ("Suite coverage: " f"{'subset' if planned.expanded_suite.is_subset else 'full'}"),
        f"Resolved BenchmarkRuns: {planned.resolved_run_count}",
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
                "Execution requires a fresh explicit formal-execution authorization; "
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
