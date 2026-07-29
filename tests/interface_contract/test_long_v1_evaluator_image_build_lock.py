from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.repository_scenario.evaluator_catalog import load_evaluator_catalog
from tools.long_v1_evaluator_images import build as image_build
from tools.long_v1_evaluator_images.build import ASSET_ROOT, TOOL_ROOT, load_lock


PROJECT_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_ROOT = PROJECT_ROOT / "benchmarks/coding_agent_memory_continuity"


def test_long_v1_image_build_lock_exactly_matches_the_evaluator_catalog() -> None:
    expanded = expand_benchmark_suite(
        BENCHMARK_ROOT / "suites/long-v1/suite.yaml",
        BENCHMARK_ROOT / "repository_scenarios",
    )
    catalog = load_evaluator_catalog(
        BENCHMARK_ROOT / "suites/long-v1/evaluator-catalog.yaml",
        expanded_suite=expanded,
    )
    locked = {entry["binding_id"]: entry for entry in load_lock()}

    assert set(locked) == {binding.binding_id for binding in catalog.bindings}
    for binding in catalog.bindings:
        entry = locked[binding.binding_id]
        assert entry["output_reference"] == binding.image_reference
        assert entry["output_content_id"] == binding.image_content_id
        assert entry["python_version"] == binding.python_version
        assert entry["dependency_versions"] == [
            {"name": value.name, "version": value.version}
            for value in binding.dependencies
        ]
        assert entry["upstream_image"] == next(
            source.reference
            for source in binding.build_sources
            if source.kind == "oci-image"
        )
        admission = json.loads((ASSET_ROOT / entry["admission_manifest"]).read_bytes())
        assert admission == {
            "schema_version": 1,
            "python_version": binding.python_version,
            "node": None,
            "cli_versions": [],
            "dependency_versions": entry["dependency_versions"],
            "tools": [],
        }

    pandas = next(binding for binding in catalog.bindings if binding.binding_id == "pandas311")
    git_source = next(source for source in pandas.build_sources if source.kind == "git-commit")
    assert image_build.load_lock_payload()["pandas_source_revision"] == git_source.reference.rsplit(
        "@", 1
    )[1]


def test_pandas_builder_uses_the_revision_parsed_from_the_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = json.loads(image_build.LOCK_PATH.read_bytes())
    changed_revision = "1" * 40
    payload["pandas_source_revision"] = changed_revision
    changed_lock = tmp_path / "image-build.lock.json"
    changed_lock.write_text(json.dumps(payload), encoding="utf-8")
    observed: list[str] = []
    monkeypatch.setattr(image_build, "LOCK_PATH", changed_lock)
    monkeypatch.setattr(
        image_build,
        "_build_validated_pandas",
        lambda _entry, _source, revision: observed.append(revision),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build.py",
            "build-validated",
            "--binding",
            "pandas311",
            "--pandas-source",
            str(tmp_path),
            "--allow-networked-build",
        ],
    )

    assert image_build.main() == 0
    assert observed == [changed_revision]


def test_pandas_builder_requires_a_completely_clean_source_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision = "1" * 40
    commands: list[list[str]] = []

    def run(command: list[str], *, cwd: Path | None = None) -> str:
        assert cwd == tmp_path
        commands.append(command)
        if command == ["git", "rev-parse", "HEAD"]:
            return revision
        if command == ["git", "status", "--porcelain", "--untracked-files=all"]:
            return "?? local-build-input"
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(image_build, "_run", run)

    with pytest.raises(RuntimeError, match="Pandas source tree is not clean"):
        image_build._build_validated_pandas({}, tmp_path, revision)

    assert commands == [
        ["git", "rev-parse", "HEAD"],
        ["git", "status", "--porcelain", "--untracked-files=all"],
    ]


def test_long_v1_image_recipes_cannot_target_the_frozen_core_runtime_image() -> None:
    recipe_bytes = b"\n".join(
        path.read_bytes()
        for path in TOOL_ROOT.rglob("*")
        if path.is_file()
    )

    assert b"agent-memory-lab-runtime@sha256:a05d78" not in recipe_bytes
    assert b"--network=none" in (TOOL_ROOT / "build.py").read_bytes()
    assert (
        b"82fa27153e5b646ecdb78cfc6ecf3e1750443892"
        in (TOOL_ROOT / "README.md").read_bytes()
    )
