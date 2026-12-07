"""Only staged Matplotlib image outputs get a fresh bounded formal tmpfs."""
from dataclasses import replace
import hashlib
from pathlib import Path, PurePosixPath
import subprocess

import pytest

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.execution.new_five_native_build import (
    MPL_ARTIFACT_DIRECTORY, MPL_ARTIFACT_TMPFS, NewFiveNativeBuildScope,
    native_build_execution, native_container_arguments, native_resources,
    formal_native_command_observation, formal_native_policy_observation,
)
from agent_memory_lab.execution.new_five_public_links import NewFivePublicLinkScope
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.evaluators.swebench_staging import RepositoryTestStagingError, stage_repository_test_candidate
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment, RepositoryRevisionEvaluatorBinding
from agent_memory_lab.models.benchmark import RepositoryTestPlan, RepositoryTestRunner
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from agent_memory_lab.workspace import WorkspaceManager
from tests.unit.test_new_five_public_links_pipeline import fixture as public_fixture
from tests.unit import test_docker_evaluation_control_plane as formal

FORMAL_IMAGE = "sha256:" + "b" * 64
AGENT_IMAGE = "sha256:" + "c" * 64
PATCH = b"diff --git a/tests/test_feature.py b/tests/test_feature.py\n--- a/tests/test_feature.py\n+++ b/tests/test_feature.py\n@@ -1 +1 @@\n-BASE = True\n+BASE = False\n"


def fixture(tmp_path, *, output=True):
    scenario, links, bundle, revision, bundle_sha = public_fixture(tmp_path, "matplotlib")
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "work", public_repository_link_scope=links)
    materialized = manager.materialize_coding_task(task_position=1)
    candidate = materialized.candidate_source
    if output:
        artifact = candidate / "result_images/subdir/figure.png"
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b"PUBLIC_PNG_OUTPUT")
    plan = RepositoryTestPlan(RepositoryTestRunner.SWEBENCH_PYTEST,
        ("tests/test_feature.py::test_feature",), ("tests/test_regression.py::test_regression",),
        (PurePosixPath("tests/test_feature.py"),))
    patch = scenario.bundle_root / "public/visible_guards/sealed.patch"
    patch.write_bytes(PATCH)
    native = NewFiveNativeBuildScope("matplotlib", scenario.scenario_id, ("synthetic",), (revision,), FORMAL_IMAGE, AGENT_IMAGE)
    return scenario, links, bundle, revision, bundle_sha, manager, candidate, patch, plan, native


def stage(parts, destination, *, artifact=MPL_ARTIFACT_DIRECTORY):
    _, links, bundle, revision, bundle_sha, _, candidate, patch, plan, _ = parts
    destination.parent.mkdir(parents=True, exist_ok=True)
    return stage_repository_test_candidate(candidate=candidate, patch=patch, destination=destination,
        baseline_bundle=bundle, baseline_revision=revision, baseline_sha256=bundle_sha, test_plan=plan,
        public_repository_link_scope=links,
        **({"formal_test_artifact_directory": artifact} if artifact is not None else {}))


def test_staging_discards_only_image_outputs_in_copy_and_preserves_original_snapshot(tmp_path):
    parts = fixture(tmp_path)
    snapshot = parts[5].freeze_evaluation_snapshot(destination=tmp_path / "work/snapshot")
    parts = (*parts[:6], snapshot, *parts[7:])
    before = candidate_tree_sha256(snapshot, public_repository_link_scope=parts[1])
    staged = stage(parts, tmp_path / "stage/candidate")
    output = staged / "result_images"
    assert output.is_dir() and not output.is_symlink() and not list(output.iterdir())
    assert (snapshot / "result_images/subdir/figure.png").read_bytes() == b"PUBLIC_PNG_OUTPUT"
    assert candidate_tree_sha256(snapshot, public_repository_link_scope=parts[1]) == before
    assert (staged / "tests/test_feature.py").read_text() == "BASE = False\n"
    assert (staged / "product.py").read_bytes() == (snapshot / "product.py").read_bytes()


@pytest.mark.parametrize("defect", ["python", "shared-object", "C", "header", "unknown-file", "symlink", "symlink-entry", "file-root"])
def test_staging_refuses_ordinary_code_and_unsafe_output_entries(tmp_path, defect):
    parts = fixture(tmp_path, output=False)
    output = parts[6] / "result_images"
    if defect == "file-root": output.write_bytes(b"PUBLIC_SOURCE")
    elif defect == "symlink": output.symlink_to(parts[6] / "tests", target_is_directory=True)
    elif defect == "symlink-entry":
        output.mkdir(); (output / "figure.png").symlink_to(parts[6] / "product.py")
    else:
        output.mkdir()
        suffix = {"python": ".py", "shared-object": ".so", "C": ".c", "header": ".h", "unknown-file": ".dat"}[defect]
        (output / ("ordinary" + suffix)).write_bytes(b"PUBLIC_SOURCE")
    with pytest.raises(RepositoryTestStagingError, match="artifact"):
        stage(parts, tmp_path / "stage/candidate")


def test_tracked_baseline_source_cannot_be_hidden_by_reserved_output_mount(tmp_path):
    parts = fixture(tmp_path, output=False)
    source = tmp_path / "original"
    tracked = source / "result_images/ordinary.py"; tracked.parent.mkdir(); tracked.write_text("VALUE = 1\n")
    for args in (("add", "--all"), ("commit", "-q", "-m", "public tracked source")):
        subprocess.run(("git", "-C", str(source), *args), capture_output=True, check=True)
    revision = subprocess.run(("git", "-C", str(source), "rev-parse", "HEAD"), capture_output=True, check=True, text=True).stdout.strip()
    bundle = tmp_path / "new.bundle"
    subprocess.run(("git", "-C", str(source), "bundle", "create", str(bundle), "--all"), capture_output=True, check=True)
    links = NewFivePublicLinkScope("matplotlib", parts[0].scenario_id, (("synthetic", revision),))
    changed = (parts[0], links, bundle, revision, hashlib.sha256(bundle.read_bytes()).hexdigest(), *parts[5:])
    with pytest.raises(RepositoryTestStagingError, match="tracked repository source"):
        stage(changed, tmp_path / "stage/candidate")


def test_legacy_staging_preserves_directory_and_arbitrary_new_path_is_rejected(tmp_path):
    parts = fixture(tmp_path)
    staged = stage(parts, tmp_path / "legacy/candidate", artifact=None)
    assert (staged / "result_images/subdir/figure.png").is_file()
    with pytest.raises(RepositoryTestStagingError, match="exact finite"):
        stage(parts, tmp_path / "unscoped/candidate", artifact="/workspace/other")


def test_each_real_staged_guard_gets_empty_formal_mount_and_diagnostic_args_stay_unchanged(tmp_path):
    parts = fixture(tmp_path)
    scenario, links, _, revision, _, manager, _, patch, plan, native = parts
    snapshot = manager.freeze_evaluation_snapshot(destination=tmp_path / "work/snapshot")
    original = candidate_tree_sha256(snapshot, public_repository_link_scope=links)
    class StageCheckingRunner(formal.ScriptedDockerRunner):
        def __init__(self): super().__init__(); self.staged_roots = []
        def __call__(self, args, timeout):
            if args[:2] == ("docker", "create"):
                mount = next(args[i+1] for i,v in enumerate(args[:-1]) if v == "--mount" and "dst=/workspace,readonly" in args[i+1])
                staged = Path(next(p[4:] for p in mount.split(",") if p.startswith("src=")))
                assert staged != snapshot and (staged / "result_images").is_dir()
                assert not list((staged / "result_images").iterdir())
                self.staged_roots.append(staged)
            return super().__call__(args, timeout)
    runner = StageCheckingRunner()
    env = DockerExecutionEnvironment(agent_image="agent@" + AGENT_IMAGE, evaluator_bindings=(
        RepositoryRevisionEvaluatorBinding(revision, "formal@" + FORMAL_IMAGE, SWEBenchEvaluator(),
            EvaluatorResourceProfile(**native_resources(native_build_execution("matplotlib")))),),
        command_runner=runner, monotonic_clock=lambda: runner.clock[0])
    env.configure_new_five_native_build(native); env.configure_public_repository_links(links)
    request = formal.evaluation_request(tmp_path / "formal")
    guard = replace(request.authoritative_guards[0], source_path=PurePosixPath("public/visible_guards/sealed.patch"),
        content_sha256=hashlib.sha256(PATCH).hexdigest(), evaluator_mount_path=PurePosixPath("/authoritative/visible/sealed.patch"), repository_test=plan)
    request = replace(request, candidate_snapshot=snapshot, scenario_bundle_root=scenario.bundle_root,
        authoritative_guards=(guard,), invocation_plan=EvaluationInvocationPlan.learning_target_regression((guard,)),
        repository_source=scenario.coding_tasks[0].repository_source,
        policies=formal.resolved_policies(replace(request.phase_deadline_policy, evaluation_phase_timeout_seconds=180)))
    result = env.run_evaluation_phase(request).result
    assert result.infrastructure_failure_reason is None
    assert len(runner.staged_roots) == len(set(runner.staged_roots)) == 2
    creates = [c for c in runner.calls if c[:2] == ("docker", "create")]
    assert all(formal_native_command_observation(c) == formal_native_policy_observation("matplotlib") for c in creates)
    assert MPL_ARTIFACT_TMPFS not in native_container_arguments(native)
    assert MPL_ARTIFACT_TMPFS in native_container_arguments(native, formal=True)
    assert candidate_tree_sha256(snapshot, public_repository_link_scope=links) == original
    assert all(not p.exists() for p in runner.staged_roots)
