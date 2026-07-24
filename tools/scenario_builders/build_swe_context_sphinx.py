#!/usr/bin/env python3
"""Build the pinned 16-task Sphinx chain from the full SWE-ContextBench tables."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from tools.scenario_builders.import_membench_world import (
    SCENARIO_STORE,
    ScenarioBuildError,
    build_repository_scenario,
)

PINNED_PAIRS = (
    ("sphinx-doc__sphinx-8282", "sphinx-doc__sphinx-8127"),
    ("sphinx-doc__sphinx-8627", "sphinx-doc__sphinx-8588"),
    ("sphinx-doc__sphinx-10614", "sphinx-doc__sphinx-11634"),
    ("sphinx-doc__sphinx-10673", "sphinx-doc__sphinx-2849"),
    ("sphinx-doc__sphinx-11510", "sphinx-doc__sphinx-11620"),
    ("sphinx-doc__sphinx-7440", "sphinx-doc__sphinx-7418"),
    ("sphinx-doc__sphinx-8265", "sphinx-doc__sphinx-9364"),
    ("sphinx-doc__sphinx-8548", "sphinx-doc__sphinx-6415"),
)
PINNED_CHAIN_SHA256 = "8d9c51bb620eb0981e1bbed27ed7c7a74b8b0ec530096469d2277e2139d62e3c"

SPECIFICATION = """# {instance_id}

The Sphinx repository is the current workspace. Implement the issue below in
production code. Do not modify tests; evaluation restores and applies the
hash-pinned upstream test patch.

## Issue

{problem_statement}
"""


def _git(repository: Path, *arguments: str, input_text: str | None = None) -> str:
    environment = {
        "PATH": os.defpath,
        "HOME": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
        "TZ": "UTC",
    }
    completed = subprocess.run(
        ("git", "-C", str(repository), *arguments),
        env=environment,
        input=input_text,
        stdin=None if input_text is not None else subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    if completed.returncode != 0:
        raise ScenarioBuildError(f"Git operation failed: {completed.stderr.strip()[:500]}")
    return completed.stdout.strip()


def _load_tasks(source: Path):
    try:
        import pandas as pd
    except ImportError as error:
        raise ScenarioBuildError(
            "building from parquet requires pandas and pyarrow; use "
            "`uv run --with pandas --with pyarrow ...`"
        ) from error
    experience = pd.read_parquet(source / "SWEContextBench_Experience.parquet")
    related = pd.read_parquet(source / "SWEContextBench_Related.parquet")
    return {
        "experience": experience.drop_duplicates("instance_id").set_index("instance_id"),
        "related": related.drop_duplicates("instance_id").set_index("instance_id"),
    }


def _step_id(instance_id: str, role: str) -> str:
    return f"{role}-{instance_id.rsplit('-', maxsplit=1)[1]}"


def _create_world(*, root: Path, source: Path, mirror: Path) -> None:
    tables = _load_tasks(source)
    steps: list[dict[str, object]] = []
    pair_map: dict[str, str] = {}
    ordered = (
        ("exp", "experience", [pair[0] for pair in PINNED_PAIRS]),
        ("rel", "related", [pair[1] for pair in PINNED_PAIRS]),
    )
    for prefix, table_name, instance_ids in ordered:
        table = tables[table_name]
        for instance_id in instance_ids:
            if instance_id not in table.index:
                raise ScenarioBuildError(f"pinned task is absent from source tables: {instance_id}")
            row = table.loc[instance_id]
            step_id = _step_id(instance_id, prefix)
            step_root = root / "steps" / step_id
            step_root.mkdir(parents=True)
            (step_root / "spec.md").write_text(
                SPECIFICATION.format(
                    instance_id=instance_id,
                    problem_statement=str(row.problem_statement).strip(),
                ),
                encoding="utf-8",
            )
            (step_root / "test_patch.diff").write_text(str(row.test_patch), encoding="utf-8")
            (step_root / "gold_patch.diff").write_text(str(row.patch), encoding="utf-8")
            steps.append(
                {
                    "id": step_id,
                    "role": "experience" if prefix == "exp" else "related",
                    "instance_id": instance_id,
                    "spec": f"steps/{step_id}/spec.md",
                    "test_patch": f"steps/{step_id}/test_patch.diff",
                    "base_commit": str(row.base_commit),
                    "version": str(row.version),
                    "fail_to_pass": json.loads(row.FAIL_TO_PASS),
                    "pass_to_pass_sample": sorted(json.loads(row.PASS_TO_PASS))[:8],
                }
            )
    for experience_id, related_id in PINNED_PAIRS:
        pair_map[_step_id(related_id, "rel")] = _step_id(experience_id, "exp")
    os.symlink(mirror.resolve(), root / "repo-mirror")
    chain = {
        "world": "swe-context-sphinx-16",
        "source": "SWE-ContextBench (jiayuanz3/SWEContextBench, MIT)",
        "repo_mirror": "repo-mirror",
        "test_runner": "swebench_pytest",
        "test_timeout_s": 900,
        "pair_map": pair_map,
        "steps": steps,
    }
    chain_bytes = (json.dumps(chain, indent=2, sort_keys=True) + "\n").encode("utf-8")
    actual_chain_hash = hashlib.sha256(chain_bytes).hexdigest()
    if actual_chain_hash != PINNED_CHAIN_SHA256:
        raise ScenarioBuildError(
            "selected SWE-ContextBench Sphinx rows do not match the pinned chain"
        )
    (root / "chain.json").write_bytes(chain_bytes)

    checkout = root / "checkout"
    subprocess.run(
        ("git", "clone", "--shared", "--quiet", str(mirror), str(checkout)),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    for step in steps:
        step_id = str(step["id"])
        _git(checkout, "checkout", "--force", "--quiet", str(step["base_commit"]))
        _git(checkout, "clean", "-fdq")
        gold_patch = (root / "steps" / step_id / "gold_patch.diff").read_text(encoding="utf-8")
        _git(checkout, "apply", "--whitespace=nowarn", "-", input_text=gold_patch)
        changed = _git(checkout, "diff", "--name-only").splitlines()
        if not changed:
            raise ScenarioBuildError(f"gold patch changed no files: {step_id}")
        for relative in changed:
            source_file = checkout / relative
            if source_file.is_file():
                destination = root / "gold" / step_id / "repo" / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_file, destination)
    shutil.rmtree(checkout)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--mirror", type=Path, required=True)
    parser.add_argument("--scenario-root", type=Path)
    arguments = parser.parse_args()
    destination = arguments.scenario_root or SCENARIO_STORE / "swe-context-sphinx-16"
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-sphinx-world-") as raw_root:
        world = Path(raw_root) / "world"
        world.mkdir()
        _create_world(root=world, source=arguments.source, mirror=arguments.mirror)
        build_repository_scenario(
            world_dir=world,
            scenario_root=destination,
            scenario_id="swe-context-sphinx-16",
        )
    print(destination)


if __name__ == "__main__":
    main()
