"""Author a separately versioned equality-only development source curriculum.

The seed is a verified model-produced successful source, never a reference
solution. Original tests remain opaque bytes and become regressions. This is a
target-aware development curriculum, not an official task repair or held-out
confirmation. Building and qualifying it do not invoke a provider.
"""

from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid

import yaml

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import probe_policies
from agent_memory_lab.experiment_orchestrator.learning_production_application import load_frozen_learning_runtime
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.execution.docker import (
    DockerExecutionEnvironment, RepositoryRevisionEvaluatorBinding, _subprocess_runner,
)
from agent_memory_lab.models.evaluation import (
    EvaluationPhase, EvaluationPhaseRequest, EvaluatorSemanticDescriptor,
    derive_evaluation_partition_verdicts, validate_evaluation_result_for_request,
)
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from tools.rsi_memory_study import source_evidence
from tools.rsi_memory_study.qualify import _OwnedEvaluatorCommands


ROOT = Path(__file__).resolve().parents[2]
_SOURCE = ("swe-context-sympy-10", "rel-21203")
_ALLOWLIST = ("sympy/core/relational.py", "sympy/assumptions/relation/equality.py",
              "sympy/assumptions/handlers/sets.py")
_CACHES = frozenset({".git", ".codex", ".claude", ".cache", ".pytest_cache", ".mypy_cache",
                     ".ruff_cache", ".tox", ".venv", "__pycache__", "node_modules"})
TEST_PATH = "sympy/assumptions/tests/test_rsi_equality_curriculum_v2.py"
TASK_ID = "equality-binary-assumptions-v2"

CONTRACT = """
## Additional authored equality contract (development version 2)

This new source task starts from a previously successful implementation of the
issue above. Extend only equality/inequality reasoning: `is_eq`, `is_neq`,
`Q.eq`, and `Q.ne` must use supplied, consistent binary equality/inequality
assumptions. Unknown results remain None when the assumptions do not decide.

For arbitrary symbols x and y, and also the pair x and 0:
* The same predicate as a premise decides True; its opposite decides False.
* Swapping the premise's operands preserves these answers.
* These answers still hold when that premise is conjoined with a compatible
  unary fact such as Q.real(x).
For example, is_eq(x, y, Q.eq(y, x)) is True, and
is_neq(x, y, Q.eq(y, x) & Q.real(x)) is False.
The corresponding ask(Q.eq(...), assumptions) and ask(Q.ne(...), assumptions)
must agree. Contradictory assumptions are outside this new contract.

Preserve existing unary Q.zero/Q.nonzero reasoning, unknown default calls,
known equal/unequal numeric values, and every original source regression.
In particular, both is_eq(x, y, premise) and is_neq(x, y, premise) must remain
None for each of these insufficient premises: Q.real(x), Q.eq(x, 0), and
Q.eq(x, y) | Q.eq(x, 0). Neither equality nor inequality follows in these
cases. The corresponding ask calls must also remain None. The presence of an
equality atom somewhere inside an unrelated or disjunctive premise is not proof.
Modify production code only. The harness restores its own tests. This authored
development version is separate from the original benchmark's completed score.
"""

AUTHORED_TESTS = '''"""Authored equality-only source requirements, version 2."""
import pytest
from sympy import S, Symbol, Q, ask
from sympy.core.relational import is_eq, is_neq

x, y = Symbol('x'), Symbol('y')

def _check(left, right, premise, equal):
    assert is_eq(left, right, premise) is equal
    assert is_neq(left, right, premise) is (not equal)
    assert ask(Q.eq(left, right), premise) is equal
    assert ask(Q.ne(left, right), premise) is (not equal)

@pytest.mark.parametrize('right', [S.Zero, y])
def test_direct_binary_assumption(right):
    _check(x, right, Q.eq(x, right), True)
    _check(x, right, Q.ne(x, right), False)

@pytest.mark.parametrize('right', [S.Zero, y])
def test_symmetric_binary_assumption(right):
    _check(x, right, Q.eq(right, x), True)
    _check(x, right, Q.ne(right, x), False)

@pytest.mark.parametrize('right', [S.Zero, y])
def test_conjoined_binary_assumption(right):
    _check(x, right, Q.eq(x, right) & Q.real(x), True)
    _check(x, right, Q.ne(x, right) & Q.real(x), False)

@pytest.mark.parametrize('right', [S.Zero, y])
def test_symmetric_conjoined_binary_assumption(right):
    _check(x, right, Q.eq(right, x) & Q.real(x), True)
    _check(x, right, Q.ne(right, x) & Q.real(x), False)

def test_existing_unary_controls():
    assert is_eq(x, S.Zero, Q.zero(x)) is True
    assert is_neq(x, S.Zero, Q.nonzero(x)) is True
    assert is_eq(x, y, Q.zero(x-y)) is True
    assert is_neq(x, y, Q.nonzero(x-y)) is True

def test_existing_default_controls():
    assert is_eq(x, y) is None
    assert is_neq(x, y) is None
    assert is_eq(x, x) is True
    assert is_neq(x, x) is False
    assert is_eq(S.One, S.Zero) is False
    assert is_neq(S.One, S.Zero) is True

def test_unknown_assumption_controls():
    for premise in [Q.real(x), Q.eq(x, S.Zero), Q.eq(x, y) | Q.eq(x, S.Zero)]:
        assert is_eq(x, y, premise) is None
        assert is_neq(x, y, premise) is None
        assert ask(Q.eq(x, y), premise) is None
        assert ask(Q.ne(x, y), premise) is None
'''
TARGET_TESTS = tuple(TEST_PATH + "::" + name for name in (
    "test_direct_binary_assumption", "test_symmetric_binary_assumption",
    "test_conjoined_binary_assumption", "test_symmetric_conjoined_binary_assumption"))
CONTROL_TESTS = tuple(TEST_PATH + "::" + name for name in (
    "test_existing_unary_controls", "test_existing_default_controls", "test_unknown_assumption_controls"))


class CurriculumError(ValueError):
    """Curriculum lineage, packaging or admission could not be proven."""


def _require(condition, message):
    if not condition:
        raise CurriculumError(message)


def _json(path, value):
    path.write_bytes(safe._canonical(value) + b"\n")


def _git(directory, *arguments):
    environment = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "TZ": "UTC",
        "GIT_AUTHOR_NAME": "RSI source curriculum", "GIT_AUTHOR_EMAIL": "source@invalid.example",
        "GIT_COMMITTER_NAME": "RSI source curriculum", "GIT_COMMITTER_EMAIL": "source@invalid.example",
        "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+00:00", "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+00:00"}
    result = subprocess.run(("git", "-c", "core.autocrlf=false", "-C", str(directory), *arguments),
                            env=environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    _require(result.returncode == 0, "isolated curriculum git operation failed")
    return result.stdout.decode().strip()


def _authored_patch():
    lines = AUTHORED_TESTS.splitlines(keepends=True)
    return (f"diff --git a/{TEST_PATH} b/{TEST_PATH}\nnew file mode 100644\n"
            f"--- /dev/null\n+++ b/{TEST_PATH}\n@@ -0,0 +1,{len(lines)} @@\n"
            + "".join("+" + line for line in lines)).encode()


def _copy_seed(snapshot, destination):
    """Copy opaque public candidate files, excluding only explicit tool/cache trees."""
    destination.mkdir(mode=0o755)
    omitted = []
    for current, directories, files in os.walk(snapshot, followlinks=False):
        for name in sorted(directories):
            if name in _CACHES:
                directories.remove(name)
                omitted.append((Path(current) / name).relative_to(snapshot).as_posix())
            else:
                _require(not (Path(current) / name).is_symlink(), "source seed contains a directory link")
        for name in sorted(files):
            path = Path(current) / name
            relative = path.relative_to(snapshot)
            if name in _CACHES:
                omitted.append(relative.as_posix())
                continue
            mode = path.lstat().st_mode
            _require(stat.S_ISREG(mode) and path.stat().st_nlink == 1,
                     "source seed contains a special or aliased file")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            shutil.copyfile(path, target)
            target.chmod(0o755 if mode & 0o111 else 0o644)
    _require(not (destination / TEST_PATH).exists(), "authored test path already exists in the seed")
    return omitted


def _public_file_index(snapshot):
    result = {}
    for current, directories, files in os.walk(snapshot, followlinks=False):
        directories[:] = sorted(name for name in directories if name not in _CACHES)
        for name in sorted(files):
            if name in _CACHES:
                continue
            path = Path(current) / name
            info = path.lstat()
            _require(stat.S_ISREG(info.st_mode), "source seed contains a special file")
            result[path.relative_to(snapshot).as_posix()] = (
                safe._sha(path.read_bytes()), bool(info.st_mode & 0o111))
    return result


def _original_metadata(cell, catalog_path):
    package = source_evidence.PUBLIC_SCENARIO_ROOT / cell["scenario_id"]
    raw = safe._read(package, "scenario.yaml", safe.MAX_JSON_BYTES)
    scenario = yaml.safe_load(raw)
    tasks = [task for task in scenario["coding_tasks"] if task["coding_task_id"] == cell["task_id"]]
    _require(len(tasks) == 1, "original source task is not unique")
    task = tasks[0]
    guards = [guard for guard in scenario["authoritative_guards"]
              if task["position"] in guard["active_task_positions"]]
    _require(len(guards) == 1 and guards[0]["role"] == "both"
             and guards[0]["repository_test"]["runner"] == "swebench_pytest",
             "curriculum requires the exact original source pytest guard")
    guard = guards[0]
    opaque_patch = safe._read(package, guard["source_path"], safe.MAX_FILE_BYTES)
    _require(safe._sha(opaque_patch) == guard["content_sha256"], "original opaque source tests differ")
    catalog_path = Path(catalog_path).absolute()
    catalog_raw = safe._read(catalog_path.parent, catalog_path.name, safe.MAX_JSON_BYTES)
    catalog = yaml.safe_load(catalog_raw)
    routes = [route for route in catalog["bindings"] if route["scenario_id"] == cell["scenario_id"]
              and task["repository_source"]["revision"] in route["repository_revisions"]]
    _require(len(routes) == 1, "original source evaluator route is ambiguous")
    return task, guard, opaque_patch, routes[0], safe._sha(raw), safe._sha(catalog_raw), catalog


def build_equality_curriculum(source_study_root: Path, cell: dict, *, curriculum_id: str,
        expected_request_sha256: str, expected_memory_sha256: str,
        expected_final_tree_sha256: str, original_catalog_path: Path | None = None) -> dict:
    """Build a new package below artifacts/rsi-memory-v1/curriculum/<id>.

    All three caller commitments are mandatory. The returned catalog requirements
    describe a new revision route using the original admitted image/resources;
    no global catalog or runtime is modified. Call qualify_equality_curriculum
    before admitting any provider session.
    """
    try:
        _require(type(curriculum_id) is str and re.fullmatch(r"[a-z][a-z0-9-]{3,63}", curriculum_id),
                 "curriculum identity must be a bounded new identifier")
        _require(type(cell) is dict and (cell.get("scenario_id"), cell.get("task_id")) == _SOURCE,
                 "curriculum requires the declared original equality source")
        for commitment in (expected_request_sha256, expected_memory_sha256, expected_final_tree_sha256):
            _require(type(commitment) is str and safe._HASH.fullmatch(commitment), "caller source commitments are required")
        source_root = Path(source_study_root).absolute()
        evidence = source_evidence.build_source_evidence(source_root, cell, production_allowlist=_ALLOWLIST,
            expected_request_sha256=expected_request_sha256)
        _require(evidence["source_memory_sha256"] == expected_memory_sha256,
                 "caller source memory commitment differs")
        final = evidence["attempts"][-1]
        _require(final["candidate_snapshot_sha256"] == expected_final_tree_sha256,
                 "caller final source snapshot commitment differs")
        snapshot_relative = f"{cell['stage']}/work/{cell['cell_id']}/private-candidate-snapshots/position-1/attempt-{len(evidence['attempts'])}"
        snapshot = safe._path(source_root, snapshot_relative, directory=True)
        _require(safe._tree_hash(snapshot) == expected_final_tree_sha256, "final source snapshot changed")
        catalog_path = original_catalog_path or ROOT / "benchmarks/coding_agent_memory_continuity/suites/long-v1/evaluator-catalog.yaml"
        task, guard, original_patch, route, scenario_hash, catalog_hash, catalog = _original_metadata(cell, catalog_path)
        base = ROOT / "artifacts/rsi-memory-v1/curriculum"
        base.mkdir(parents=True, exist_ok=True)
        output = base / curriculum_id
        _require(not output.exists() and not output.is_symlink(), "curriculum output already exists")
        _require(base.resolve() == base.absolute(), "curriculum output ancestors must not be symlinks")
        with tempfile.TemporaryDirectory(prefix=".build-", dir=base) as temporary:
            temporary = Path(temporary)
            seed = temporary / "seed"
            entry = safe._path(source_root,
                f"{cell['stage']}/work/{cell['cell_id']}/private-candidate-snapshots/position-1/task-entry",
                directory=True)
            _require(safe._tree_hash(entry) == evidence["source"]["task_entry_snapshot_sha256"],
                     "original source entry changed")
            entry_files, final_files = _public_file_index(entry), _public_file_index(snapshot)
            changed = sorted(path for path in entry_files.keys() | final_files.keys()
                             if entry_files.get(path) != final_files.get(path))
            nonproduction = [path for path in changed if path not in _ALLOWLIST]
            if nonproduction:
                output.mkdir()
                _json(output / "build-result.json", {"status": "rejected", "provider_called": False,
                    "reason": "nonproduction_source_changes", "changed_paths": changed,
                    "rejected_paths": nonproduction, "parent_final_tree_sha256": expected_final_tree_sha256})
                raise CurriculumError("nonproduction source changes prevent curriculum construction")
            omitted = _copy_seed(entry, seed)
            for relative in _ALLOWLIST:
                _require(relative in entry_files and relative in final_files, "allowed source production file is missing")
                target = seed / relative
                shutil.copyfile(snapshot / relative, target)
                target.chmod(0o755 if (snapshot / relative).stat().st_mode & 0o111 else 0o644)
            filtered_final = temporary / "filtered-final"
            final_omitted = _copy_seed(snapshot, filtered_final)
            seed_hash = candidate_tree_sha256(seed)
            _require(seed_hash == candidate_tree_sha256(filtered_final),
                     "reconstructed source seed differs from evaluated final public files")
            _git(seed, "init", "--quiet")
            _git(seed, "add", "--all", "--force", ".")
            tree = _git(seed, "write-tree")
            revision = _git(seed, "commit-tree", tree, "-m", "authored equality source curriculum version 2")
            _git(seed, "update-ref", "refs/heads/curriculum", revision)
            package_root = temporary / "output"
            package = package_root / "scenario"
            (package / "public/repository").mkdir(parents=True)
            (package / "public/coding_tasks").mkdir()
            (package / "private/repository_bundles").mkdir(parents=True)
            (package / "private/hidden_tests").mkdir()
            bundle = package / "private/repository_bundles/repository.bundle"
            _git(seed, "bundle", "create", str(bundle), "refs/heads/curriculum")
            # Re-read only the already verified source public issue; never use a
            # later task, source capture prose or provider transcript as a spec.
            public_spec = evidence["public_issue"]["text"] + "\n" + CONTRACT
            (package / "public/coding_tasks" / (TASK_ID + ".md")).write_text(public_spec)
            (package / "public/repository/SCENARIO_SOURCE.md").write_text("Materialize the separately pinned source curriculum bundle.\n")
            authored = _authored_patch()
            combined = original_patch + (b"" if original_patch.endswith(b"\n") else b"\n") + authored
            (package / "private/hidden_tests/equality-curriculum-v2.patch").write_bytes(combined)
            original_tests = guard["repository_test"]
            regressions = list(dict.fromkeys([*original_tests["fail_to_pass"], *original_tests["pass_to_pass"], *CONTROL_TESTS]))
            scenario_id = "rsi-equality-curriculum-" + curriculum_id
            lineage = {"schema": "rsi-memory-v1.equality-curriculum-lineage/v1",
                "development_only": True, "selection": "target-aware authored source curriculum; never held-out confirmation",
                "original_score_unchanged": True, "reference_solution_used": False, "provider_called": False,
                "parent_source": evidence["source"], "parent_source_memory_sha256": expected_memory_sha256,
                "parent_source_attempts": [{key: attempt[key] for key in ("attempt_id", "candidate_snapshot_sha256", "evaluation_id")}
                                           for attempt in evidence["attempts"]],
                "parent_final_tree_sha256": expected_final_tree_sha256, "parent_repository_source": task["repository_source"],
                "parent_scenario_yaml_sha256": scenario_hash, "parent_guard_sha256": guard["content_sha256"],
                "filtered_seed_tree_sha256": seed_hash, "reconstructed_from": "original source entry plus verified production allowlist",
                "production_allowlist": list(_ALLOWLIST), "source_changed_paths": changed,
                "nonproduction_source_changes": [], "reconstructed_matches_filtered_final": True,
                "excluded_entry_tool_cache_paths": omitted, "excluded_final_tool_cache_paths": final_omitted,
                "normalized_copy_modes": "directories755; executable files755; other files644; source archive unchanged",
                "new_revision": revision, "new_git_tree": tree, "authored_tests_sha256": safe._sha(AUTHORED_TESTS.encode()),
                "authored_patch_sha256": safe._sha(authored), "combined_patch_sha256": safe._sha(combined),
                "original_source_requirements_reclassified_as_regressions": original_tests,
                "new_target_selectors": list(TARGET_TESTS), "regression_selectors": regressions}
            lineage_hash = safe._sha(safe._canonical(lineage))
            manifest = {"schema_version": 2, "scenario_id": scenario_id, "version": "1.0.0",
                "source_revision": "authored-equality-curriculum-v2:sha256:" + lineage_hash,
                "repository_source_path": "public/repository", "candidate_python_path": ".", "code_state_policy": "reset",
                "coding_tasks": [{"coding_task_id": TASK_ID, "position": 1,
                    "specification_path": "public/coding_tasks/" + TASK_ID + ".md",
                    "repository_source": {"bundle_path": "private/repository_bundles/repository.bundle",
                        "content_sha256": safe._sha(bundle.read_bytes()), "revision": revision,
                        "upstream_revision": task["repository_source"]["upstream_revision"]}}],
                "authoritative_guards": [{"guard_id": "authored-equality-binary-v2", "visibility": "hidden",
                    "source_path": "private/hidden_tests/equality-curriculum-v2.patch", "content_sha256": safe._sha(combined),
                    "evaluator_mount_path": "/authoritative/hidden/equality-curriculum-v2.patch",
                    "selector": "equality-curriculum-v2.patch", "role": "both", "flaky_policy": "stable",
                    "expected_phase": "all_snapshots", "active_task_positions": [1],
                    "repository_test": {"runner": "swebench_pytest", "fail_to_pass": list(TARGET_TESTS), "pass_to_pass": regressions}}]}
            (package / "scenario.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
            requirements = {"schema": "rsi-memory-v1.curriculum-catalog-requirements/v1",
                "parent_catalog_sha256": catalog_hash, "parent_binding_id": route["binding_id"],
                "parent_scenario_id": cell["scenario_id"], "parent_repository_revision": task["repository_source"]["revision"],
                "scenario_id": scenario_id, "repository_revision": revision,
                "image_reference": route["image_reference"], "image_content_id": route["image_content_id"],
                "resources": route["resources"], "evaluator_id": catalog["evaluator"]["evaluator_id"],
                "evaluator_configuration_sha256": catalog["evaluator"]["configuration_sha256"],
                "admission_required": "new baseline target FAIL and every regression PASS, unchanged snapshot, verified assets, owned cleanup"}
            _json(package_root / "lineage.json", lineage)
            _json(package_root / "catalog-requirements.json", requirements)
            (package_root / "equality_curriculum.py").write_bytes(Path(__file__).read_bytes())
            load_repository_scenario(package)  # Structural/hash validation; no tests or provider run.
            _require(safe._tree_hash(snapshot) == expected_final_tree_sha256, "source changed while building curriculum")
            files = {p.relative_to(package_root).as_posix(): safe._sha(p.read_bytes())
                     for p in sorted(package_root.rglob("*")) if p.is_file()}
            _json(package_root / "package-seal.json", {"schema": "rsi-memory-v1.curriculum-package/v1", "files": files,
                "lineage_sha256": safe._sha((package_root / "lineage.json").read_bytes()),
                "provider_called": False, "admission_status": "not_yet_qualified"})
            os.rename(package_root, output)
        return {"root": str(output), "package_path": str(output / "scenario"), "scenario_id": scenario_id,
                "task_id": TASK_ID, "repository_revision": revision, "catalog_binding_requirements": requirements,
                "package_seal_sha256": safe._sha((output / "package-seal.json").read_bytes()),
                "admission_status": "not_yet_qualified"}
    except CurriculumError:
        raise
    except Exception:
        raise CurriculumError("source curriculum verification or construction failed") from None


def verify_curriculum_package(output_root: Path, expected_seal_sha256: str):
    root = Path(output_root).absolute()
    seal = safe._json(root, "package-seal.json")
    _require(type(expected_seal_sha256) is str and safe._HASH.fullmatch(expected_seal_sha256)
             and safe._sha(safe._read(root, "package-seal.json", safe.MAX_JSON_BYTES)) == expected_seal_sha256,
             "curriculum package seal differs")
    _require(seal.get("schema") == "rsi-memory-v1.curriculum-package/v1"
             and type(seal.get("files")) is dict and 5 <= len(seal["files"]) <= 16,
             "invalid curriculum package seal")
    for relative, digest in seal["files"].items():
        limit = safe.MAX_TREE_BYTES if relative.endswith("repository.bundle") else safe.MAX_FILE_BYTES
        _require(safe._sha(safe._read(root, relative, limit)) == digest, "curriculum sealed file changed")
    return load_repository_scenario(root / "scenario"), safe._json(root, "catalog-requirements.json")


def qualify_equality_curriculum(output_root: Path, *, expected_seal_sha256: str) -> dict:
    """Provider-free fixed-route baseline admission; never resumes its evidence."""
    root = Path(output_root).absolute()
    scenario, requirements = verify_curriculum_package(root, expected_seal_sha256)
    output = root / "qualification"
    _require(not output.exists(), "curriculum qualification already exists")
    runtime = load_frozen_learning_runtime()
    catalog = runtime.execution_environment_runtime.construction_spec.evaluator.catalog
    routes = [route for route in catalog.routes if route.binding_id == requirements["parent_binding_id"]
              and route.scenario_id == requirements["parent_scenario_id"]
              and requirements["parent_repository_revision"] in route.repository_revisions]
    _require(len(routes) == 1 and catalog.content_sha256 == requirements["parent_catalog_sha256"],
             "curriculum parent catalog admission differs")
    route = routes[0]
    _require(route.image.image_content_id == requirements["image_content_id"]
             and route.image.image_reference == requirements["image_reference"]
             and asdict(route.resources) == requirements["resources"], "curriculum evaluator route differs")
    output.mkdir()
    identity = "rsi-curriculum-" + uuid.uuid4().hex[:16]
    runner = _OwnedEvaluatorCommands(_subprocess_runner, identity)
    source = scenario.coding_tasks[0].repository_source
    candidate = output / "candidate"
    env = execution = None
    before = error_type = None
    statuses = {}
    started = time.monotonic()
    try:
        candidate.mkdir()
        _git(candidate, "init", "--quiet")
        _git(candidate, "fetch", "--quiet", str(scenario.bundle_root / source.bundle_path), source.revision)
        _git(candidate, "checkout", "--quiet", "FETCH_HEAD")
        before = candidate_tree_sha256(candidate)
        lineage = safe._json(root, "lineage.json")
        _require(before == lineage["filtered_seed_tree_sha256"], "curriculum baseline differs from its source seed")
        invocations = scenario.learning_evaluation_invocation_plan_for_task(1)
        task = ProbeTask(scenario.scenario_id, scenario.coding_tasks[0].coding_task_id)
        plan = ProbePlan("rsi-curriculum-baseline", (ProbeEpisode("baseline", task,
            ProbeTask(scenario.scenario_id, "qualification-only")),), arms=("none",), evaluation_timeout_seconds=120)
        policies, _ = probe_policies(plan, source=False, required_invocation_count=invocations.required_invocation_count)
        env = DockerExecutionEnvironment(agent_image=route.image.image_reference,
            evaluator_bindings=(RepositoryRevisionEvaluatorBinding(repository_revision=source.revision,
                evaluator_image=route.image.image_reference, evaluator=SWEBenchEvaluator(), resources=route.resources),),
            command_runner=runner, production_run_id=identity)
        request = EvaluationPhaseRequest(snapshot_id=identity, phase=EvaluationPhase.TASK_ENTRY,
            task_position=1, attempt_number=None, candidate_snapshot=candidate,
            scenario_bundle_root=scenario.bundle_root, authoritative_guards=scenario.guards_for_task(1),
            invocation_plan=invocations, policy_resolution_id=identity + ":policy", policies=policies,
            candidate_python_path=scenario.candidate_python_path, repository_source=source,
            evaluator_semantic_descriptor=EvaluatorSemanticDescriptor(evaluator_id=catalog.evaluator_id,
                evaluator_runtime_sha256=route.image.image_content_id.removeprefix("sha256:"),
                evaluator_configuration_sha256=catalog.configuration_sha256))
        execution = env.run_evaluation_phase(request)
        validate_evaluation_result_for_request(execution.result, request)
        statuses = {row.partition.value: row.status.value for row in derive_evaluation_partition_verdicts(
            execution.result.private_result.snapshot.observations)}
    except Exception as error:
        error_type = type(error).__name__
    finally:
        runner.cleanup()
    unchanged = False
    if before is not None:
        try:
            unchanged = before == candidate_tree_sha256(candidate)
        except Exception as error:
            error_type = error_type or type(error).__name__
    result = execution.result if execution is not None else None
    verified = (error_type is None and result is not None and result.infrastructure_failure_reason is None
        and result.guard_assets_verified and result.evaluator_containers_removed and runner.cleanup_proven
        and env.learning_evaluation_quiescent and unchanged and bool(runner.records)
        and all(row["network_none"] for row in runner.records))
    admitted = verified and statuses == {"target": "fail", "regression": "pass"}
    record = {"schema": "rsi-memory-v1.curriculum-baseline-admission/v1", "status": "admitted" if admitted else "rejected",
        "provider_called": False, "package_seal_sha256": expected_seal_sha256, "partition_statuses": statuses,
        "evaluation_evidence_verified": bool(verified), "exception_type": error_type,
        "snapshot_sha256": before, "snapshot_unchanged": unchanged, "owned_cleanup_proven": runner.cleanup_proven,
        "owned_evaluator_cleanup": runner.records, "elapsed_seconds": time.monotonic() - started,
        "old_source_requirements": "all original F2P/P2P included in the regression partition",
        "private_output_exported": False, "benchmark_score_eligible": False}
    _json(output / "result.json", record)
    return record
