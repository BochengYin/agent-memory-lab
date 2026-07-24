#!/usr/bin/env python3
"""Build three pinned, long FeatureBench Pandas lv1 tasks as a reset scenario."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from tools.scenario_builders.import_membench_world import (
    SCENARIO_STORE,
    ScenarioBuildError,
    build_repository_scenario,
)

PINNED_INSTANCE_IDS = (
    "pandas-dev__pandas.82fa2715.test_info.d8a64ebf.lv1",
    "pandas-dev__pandas.82fa2715.test_all_methods.c74b49a1.lv1",
    "pandas-dev__pandas.82fa2715.test_describe.3b919815.lv1",
)
FEATUREBENCH_SOURCE_REVISION = "445dcbaec0b2e136061b0acb54e753c0a9f1888e"
FEATUREBENCH_DATASET_SHA256 = (
    "47ff08b5630b90361551428d678e73cde7956003e9c613860284c3004c2cb1e4"
)


def _environment() -> dict[str, str]:
    return {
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


def _git(repository: Path, *arguments: str, input_text: str | None = None) -> str:
    completed = subprocess.run(
        ("git", "-C", str(repository), *arguments),
        env=_environment(),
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


def _as_strings(value: object) -> list[str]:
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            return [value]
        value = decoded
    try:
        values = list(value)  # type: ignore[arg-type]
    except TypeError as error:
        raise ScenarioBuildError("FeatureBench selector list is invalid") from error
    if any(not isinstance(item, str) or not item for item in values):
        raise ScenarioBuildError("FeatureBench selector list contains an invalid path")
    return values


def _patch_paths(patch_text: str) -> tuple[PurePosixPath, ...]:
    pairs = re.findall(r"^diff --git a/(\S+) b/(\S+)$", patch_text, re.MULTILINE)
    if not pairs:
        raise ScenarioBuildError("FeatureBench corruption patch has no file targets")
    paths: list[PurePosixPath] = []
    for before, after in pairs:
        if before != after:
            raise ScenarioBuildError("FeatureBench corruption patch rename is unsupported")
        path = PurePosixPath(after)
        if path.is_absolute() or ".." in path.parts:
            raise ScenarioBuildError("FeatureBench corruption patch path is unsafe")
        if path not in paths:
            paths.append(path)
    return tuple(paths)


def _step_id(instance_id: str) -> str:
    test_name = instance_id.split(".")[2]
    return f"large-{test_name.replace('_', '-')}"


def _load_rows(dataset_path: Path):
    try:
        import pandas as pd
    except ImportError as error:
        raise ScenarioBuildError(
            "building FeatureBench requires pandas and pyarrow; use "
            "`uv run --with pandas --with pyarrow ...`"
        ) from error
    table = pd.read_parquet(dataset_path).drop_duplicates("instance_id").set_index("instance_id")
    rows = []
    for instance_id in PINNED_INSTANCE_IDS:
        if instance_id not in table.index:
            raise ScenarioBuildError(f"pinned FeatureBench task is absent: {instance_id}")
        rows.append(table.loc[instance_id])
    return rows


def _create_world(
    *,
    root: Path,
    dataset_path: Path,
    source_mirror: Path,
) -> None:
    dataset_hash = hashlib.sha256(dataset_path.read_bytes()).hexdigest()
    if dataset_hash != FEATUREBENCH_DATASET_SHA256:
        raise ScenarioBuildError("FeatureBench dataset does not match the pinned full split")
    rows = _load_rows(dataset_path)
    checkout = root / "checkout"
    subprocess.run(
        ("git", "clone", "--shared", "--quiet", str(source_mirror), str(checkout)),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    _git(checkout, "config", "user.name", "Agent Memory Lab Scenario Builder")
    _git(checkout, "config", "user.email", "builder@agent-memory-lab.invalid")
    steps: list[dict[str, object]] = []
    for row in rows:
        instance_id = str(row.name)
        step_id = _step_id(instance_id)
        base_commit = str(row.base_commit)
        mask_patch = str(row.patch)
        deletion_patch = str(row.test_patch)
        fail_to_pass = _as_strings(row.FAIL_TO_PASS)
        pass_to_pass = _as_strings(row.PASS_TO_PASS)
        _git(checkout, "checkout", "--force", "--quiet", base_commit)
        _git(checkout, "clean", "-fdq")

        reference_root = root / "gold" / step_id / "repo"
        for path in _patch_paths(mask_patch):
            if "tests" in path.parts or path.name.startswith("test_"):
                continue
            source = checkout / Path(*path.parts)
            if not source.is_file():
                raise ScenarioBuildError(
                    f"FeatureBench gold source is not an existing file: {path}"
                )
            destination = reference_root / Path(*path.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        if not any(path.is_file() for path in reference_root.rglob("*")):
            raise ScenarioBuildError(f"FeatureBench reference solution is empty: {step_id}")

        _git(checkout, "apply", "--whitespace=nowarn", "-", input_text=mask_patch)
        _git(checkout, "apply", "--whitespace=nowarn", "-", input_text=deletion_patch)
        _git(checkout, "add", "--all")
        _git(
            checkout,
            "commit",
            "--quiet",
            "--no-verify",
            "--message",
            f"FeatureBench masked baseline: {instance_id}",
        )
        masked_revision = _git(checkout, "rev-parse", "HEAD")
        _git(checkout, "branch", "--force", f"snapshots/{step_id}", masked_revision)

        for test_path in fail_to_pass:
            _git(checkout, "checkout", base_commit, "--", test_path)
        restoration_patch = _git(checkout, "diff", "HEAD", "--", *fail_to_pass)
        if not restoration_patch:
            raise ScenarioBuildError(f"FeatureBench test restoration patch is empty: {step_id}")
        _git(checkout, "reset", "--hard", "--quiet", masked_revision)

        step_root = root / "steps" / step_id
        step_root.mkdir(parents=True)
        (step_root / "spec.md").write_text(
            f"# {instance_id}\n\n## Issue\n\n{str(row.problem_statement).strip()}\n",
            encoding="utf-8",
        )
        (step_root / "test_patch.diff").write_text(
            restoration_patch + "\n",
            encoding="utf-8",
        )
        (step_root / "gold_patch.diff").write_text(mask_patch, encoding="utf-8")
        steps.append(
            {
                "id": step_id,
                "role": "large_feature",
                "instance_id": instance_id,
                "spec": f"steps/{step_id}/spec.md",
                "test_patch": f"steps/{step_id}/test_patch.diff",
                "base_commit": masked_revision,
                "upstream_revision": base_commit,
                "version": "featurebench-lv1",
                "fail_to_pass": fail_to_pass,
                "pass_to_pass_sample": pass_to_pass[:5],
            }
        )

    subprocess.run(
        ("git", "clone", "--bare", "--quiet", str(checkout), str(root / "repo-mirror")),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )
    shutil.rmtree(checkout)
    chain = {
        "world": "featurebench-pandas-large-3",
        "source": (
            "FeatureBench full split (LiberCoders/FeatureBench, MIT), "
            f"dataset-sha256:{dataset_hash}, source-revision:{FEATUREBENCH_SOURCE_REVISION}"
        ),
        "repo_mirror": "repo-mirror",
        "test_runner": "swebench_pytest",
        "test_timeout_s": 1800,
        "pair_map": {},
        "steps": steps,
    }
    (root / "chain.json").write_text(
        json.dumps(chain, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--mirror", type=Path, required=True)
    parser.add_argument("--scenario-root", type=Path)
    arguments = parser.parse_args()
    destination = arguments.scenario_root or SCENARIO_STORE / "featurebench-pandas-large-3"
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-featurebench-world-") as raw_root:
        world = Path(raw_root) / "world"
        world.mkdir()
        _create_world(
            root=world,
            dataset_path=arguments.dataset,
            source_mirror=arguments.mirror,
        )
        build_repository_scenario(
            world_dir=world,
            scenario_root=destination,
            scenario_id="featurebench-pandas-large-3",
        )
    print(destination)


if __name__ == "__main__":
    main()
