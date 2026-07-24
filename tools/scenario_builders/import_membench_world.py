#!/usr/bin/env python3
"""Import one reset-style membench SWE-ContextBench world as a RepositoryScenario."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from agent_memory_lab.repository_scenario.test_patch import (  # noqa: E402
    repository_test_patch_targets,
)

SCENARIO_STORE = (
    PROJECT_ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios"
)


class ScenarioBuildError(RuntimeError):
    """A pinned source world could not be converted reproducibly."""


def _run(
    arguments: tuple[str, ...],
    *,
    cwd: Path | None = None,
    environment: dict[str, str] | None = None,
) -> str:
    try:
        completed = subprocess.run(
            arguments,
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ScenarioBuildError(f"command failed: {arguments[0]}") from error
    if completed.returncode != 0:
        raise ScenarioBuildError(
            f"command failed: {arguments[0]}: {completed.stderr.strip()[:500]}"
        )
    return completed.stdout.strip()


def _git_environment(alternate_objects: Path | None = None) -> dict[str, str]:
    environment = {
        "PATH": os.defpath,
        "HOME": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "Agent Memory Lab Scenario Builder",
        "GIT_AUTHOR_EMAIL": "builder@agent-memory-lab.invalid",
        "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+00:00",
        "GIT_COMMITTER_NAME": "Agent Memory Lab Scenario Builder",
        "GIT_COMMITTER_EMAIL": "builder@agent-memory-lab.invalid",
        "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+00:00",
        "LC_ALL": "C",
        "TZ": "UTC",
    }
    if alternate_objects is not None:
        environment["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(alternate_objects)
    return environment


def _load_chain(world_dir: Path) -> dict[str, object]:
    try:
        chain = json.loads((world_dir / "chain.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ScenarioBuildError("world chain.json is unavailable or invalid") from error
    if not isinstance(chain, dict) or not isinstance(chain.get("steps"), list):
        raise ScenarioBuildError("world chain.json must contain a steps list")
    if chain.get("test_runner") not in {"swebench_django", "swebench_pytest"}:
        raise ScenarioBuildError("world must use a supported SWE-bench test runner")
    return chain


def _source_specification(raw_specification: str) -> str:
    marker = "## Issue\n"
    if marker not in raw_specification:
        raise ScenarioBuildError("world specification has no Issue section")
    title, issue = raw_specification.split(marker, maxsplit=1)
    heading = title.splitlines()[0]
    return (
        f"{heading}\n\n"
        "Work in the current repository root. Implement the requested change in production "
        "code. Do not modify tests; the harness restores and applies its own hash-pinned "
        "tests during evaluation.\n\n"
        f"## Issue\n\n{issue.strip()}\n"
    )


def _create_snapshot_bundle(
    *,
    mirror: Path,
    steps: list[dict[str, object]],
    bundle: Path,
    temporary_root: Path,
) -> dict[str, str]:
    if not (mirror / "objects").is_dir():
        raise ScenarioBuildError("world repo-mirror must be a bare Git repository")
    snapshot_repository = temporary_root / "snapshot-repository.git"
    _run(("git", "init", "--bare", "--quiet", str(snapshot_repository)))
    environment = _git_environment(mirror.resolve() / "objects")
    revisions: dict[str, str] = {}
    for raw_step in steps:
        step_id = str(raw_step["id"])
        upstream_revision = str(raw_step["base_commit"])
        tree = _run(
            ("git", "--git-dir", str(mirror), "rev-parse", f"{upstream_revision}^{{tree}}"),
            environment=environment,
        )
        synthetic_revision = _run(
            (
                "git",
                "--git-dir",
                str(snapshot_repository),
                "commit-tree",
                tree,
                "-m",
                f"{step_id}: snapshot of {upstream_revision}",
            ),
            environment=environment,
        )
        _run(
            (
                "git",
                "--git-dir",
                str(snapshot_repository),
                "update-ref",
                f"refs/heads/tasks/{step_id}",
                synthetic_revision,
            ),
            environment=environment,
        )
        revisions[step_id] = synthetic_revision
    bundle.parent.mkdir(parents=True)
    _run(
        (
            "git",
            "-c",
            "pack.threads=1",
            "-c",
            "pack.useBitmaps=false",
            "--git-dir",
            str(snapshot_repository),
            "bundle",
            "create",
            str(bundle),
            "--all",
        ),
        environment=environment,
    )
    return revisions


def build_repository_scenario(
    *,
    world_dir: Path,
    scenario_root: Path,
    scenario_id: str,
) -> Path:
    """Build a new immutable scenario directory and return its path."""

    world_dir = world_dir.resolve()
    if scenario_root.exists():
        raise ScenarioBuildError(f"scenario destination already exists: {scenario_root}")
    chain = _load_chain(world_dir)
    steps = chain["steps"]
    assert isinstance(steps, list)
    if not steps:
        raise ScenarioBuildError("world has no steps")
    normalized_steps: list[dict[str, object]] = []
    for raw_step in steps:
        if not isinstance(raw_step, dict):
            raise ScenarioBuildError("world step must be a mapping")
        normalized_steps.append(raw_step)

    scenario_root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=f"agent-memory-lab-{scenario_id}-",
        dir=scenario_root.parent,
    ) as temporary_raw:
        temporary_root = Path(temporary_raw)
        output = temporary_root / scenario_id
        (output / "public/repository").mkdir(parents=True)
        (output / "public/repository/SCENARIO_SOURCE.md").write_text(
            "This placeholder is not materialized. Each CodingTask uses its own "
            "hash-pinned offline repository snapshot.\n",
            encoding="utf-8",
        )
        specifications = output / "public/coding_tasks"
        patches = output / "private/hidden_tests"
        references = output / "private/reference_solutions"
        specifications.mkdir(parents=True)
        patches.mkdir(parents=True)
        references.mkdir(parents=True)
        bundle = output / "private/repository_bundles/repository.bundle"
        revisions = _create_snapshot_bundle(
            mirror=world_dir / str(chain["repo_mirror"]),
            steps=normalized_steps,
            bundle=bundle,
            temporary_root=temporary_root,
        )
        bundle_hash = hashlib.sha256(bundle.read_bytes()).hexdigest()

        tasks: list[dict[str, object]] = []
        guards: list[dict[str, object]] = []
        source_steps: list[dict[str, object]] = []
        for position, step in enumerate(normalized_steps, start=1):
            step_id = str(step["id"])
            raw_spec = (world_dir / str(step["spec"])).read_text(encoding="utf-8")
            spec_path = specifications / f"{step_id}.md"
            spec_path.write_text(_source_specification(raw_spec), encoding="utf-8")
            patch_source = world_dir / str(step["test_patch"])
            patch_path = patches / f"{step_id}.patch"
            shutil.copyfile(patch_source, patch_path)
            repository_test_patch_targets(patch_path.read_text(encoding="utf-8"))
            reference_source = world_dir / "gold" / step_id / "repo"
            if not reference_source.is_dir():
                raise ScenarioBuildError(f"world reference solution is unavailable: {step_id}")
            shutil.copytree(reference_source, references / step_id)
            upstream_revision = str(step.get("upstream_revision", step["base_commit"]))
            tasks.append(
                {
                    "coding_task_id": step_id,
                    "position": position,
                    "specification_path": f"public/coding_tasks/{step_id}.md",
                    "reference_solution_path": f"private/reference_solutions/{step_id}",
                    "repository_source": {
                        "bundle_path": "private/repository_bundles/repository.bundle",
                        "content_sha256": bundle_hash,
                        "revision": revisions[step_id],
                        "upstream_revision": upstream_revision,
                    },
                }
            )
            guards.append(
                {
                    "guard_id": f"{step_id}-repository-tests",
                    "visibility": "hidden",
                    "source_path": f"private/hidden_tests/{step_id}.patch",
                    "content_sha256": hashlib.sha256(patch_path.read_bytes()).hexdigest(),
                    "evaluator_mount_path": f"/authoritative/hidden/{step_id}.patch",
                    "selector": f"{step_id}.patch",
                    "role": "both",
                    "flaky_policy": "stable",
                    "expected_phase": "all_snapshots",
                    "active_task_positions": [position],
                    "repository_test": {
                        "runner": str(chain["test_runner"]),
                        "fail_to_pass": list(step["fail_to_pass"]),
                        "pass_to_pass": list(step.get("pass_to_pass_sample", [])),
                    },
                }
            )
            source_steps.append(
                {
                    "coding_task_id": step_id,
                    "instance_id": str(step["instance_id"]),
                    "role": str(step["role"]),
                    "upstream_revision": upstream_revision,
                    "version": str(step["version"]),
                }
            )

        chain_hash = hashlib.sha256((world_dir / "chain.json").read_bytes()).hexdigest()
        source_metadata = {
            "schema_version": 1,
            "source": str(chain["source"]),
            "source_chain_sha256": chain_hash,
            "source_world": str(chain["world"]),
            "pair_map": chain.get("pair_map", {}),
            "steps": source_steps,
        }
        (output / "private/source_metadata.json").write_text(
            json.dumps(source_metadata, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        manifest = {
            "schema_version": 2,
            "scenario_id": scenario_id,
            "version": "1.0.0",
            "source_revision": f"membench-chain-sha256:{chain_hash}",
            "repository_source_path": "public/repository",
            "candidate_python_path": ".",
            "code_state_policy": "reset",
            "coding_tasks": tasks,
            "authoritative_guards": guards,
        }
        (output / "scenario.yaml").write_text(
            yaml.safe_dump(manifest, sort_keys=False, width=100),
            encoding="utf-8",
        )
        os.replace(output, scenario_root)
    return scenario_root


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--world-dir", type=Path, required=True)
    parser.add_argument("--scenario-id", required=True)
    parser.add_argument("--scenario-root", type=Path)
    arguments = parser.parse_args()
    destination = arguments.scenario_root or SCENARIO_STORE / arguments.scenario_id
    built = build_repository_scenario(
        world_dir=arguments.world_dir,
        scenario_root=destination,
        scenario_id=arguments.scenario_id,
    )
    print(built)


if __name__ == "__main__":
    main()
