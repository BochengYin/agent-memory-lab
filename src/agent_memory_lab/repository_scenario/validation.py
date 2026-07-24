"""Load RepositoryScenario manifests into validated typed models."""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path, PurePosixPath
from typing import Any

from agent_memory_lab.manifest_validation import ManifestReader
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    CodeStatePolicy,
    CodingTask,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
    RepositoryTestPlan,
    RepositoryTestRunner,
    RepositoryScenario,
    TaskRepositorySource,
)
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.repository_scenario.test_patch import (
    RepositoryTestPatchError,
    is_repository_test_path,
    repository_test_patch_result_paths,
)


class RepositoryScenarioValidationError(ValueError):
    """A RepositoryScenario bundle is unsafe or inconsistent."""


MANIFEST = ManifestReader(RepositoryScenarioValidationError)


def load_repository_scenario(scenario_root: Path) -> RepositoryScenario:
    if scenario_root.is_symlink():
        raise RepositoryScenarioValidationError("scenario bundle root cannot be a symlink")
    root = scenario_root.resolve()
    for path in root.rglob("*"):
        if path.is_symlink():
            raise RepositoryScenarioValidationError(
                f"scenario bundle cannot contain symlink: {path.relative_to(root)}"
            )
    manifest = MANIFEST.load_mapping(root / "scenario.yaml")
    schema_version = MANIFEST.required_positive_int(manifest, "schema_version")
    if schema_version not in {1, 2}:
        raise RepositoryScenarioValidationError(f"unsupported schema_version: {schema_version}")
    repository_source_path = MANIFEST.relative_path(
        MANIFEST.required_string(manifest, "repository_source_path"),
        "repository_source_path",
    )
    repository_source = _resolve_existing(root, repository_source_path, "repository_source_path")
    if not repository_source.is_dir():
        raise RepositoryScenarioValidationError("repository_source_path must name a directory")
    if not repository_source_path.is_relative_to(PurePosixPath("public/repository")):
        raise RepositoryScenarioValidationError(
            "repository_source_path must stay under public/repository"
        )

    code_state_policy = MANIFEST.enum_value(
        CodeStatePolicy,
        MANIFEST.required_string(manifest, "code_state_policy"),
        "code_state_policy",
    )
    coding_tasks = _load_coding_tasks(
        root,
        MANIFEST.required_list(manifest, "coding_tasks"),
        schema_version=schema_version,
    )
    if (
        any(task.repository_source is not None for task in coding_tasks)
        and code_state_policy is not CodeStatePolicy.RESET
    ):
        raise RepositoryScenarioValidationError(
            "task repository sources require code_state_policy reset"
        )
    guards = _load_guards(
        root,
        repository_source,
        MANIFEST.required_list(manifest, "authoritative_guards"),
        valid_task_positions=frozenset(task.position for task in coding_tasks),
        schema_version=schema_version,
    )
    for task in coding_tasks:
        if not any(guard.is_active_for_task(task.position) for guard in guards):
            raise RepositoryScenarioValidationError(
                f"CodingTask position {task.position} has no active authoritative guards"
            )
    candidate_python_path = _candidate_python_path(
        manifest,
        repository_source=repository_source,
    )
    return RepositoryScenario(
        schema_version=schema_version,
        scenario_id=MANIFEST.required_identifier(manifest, "scenario_id"),
        version=MANIFEST.required_string(manifest, "version"),
        source_revision=MANIFEST.required_string(manifest, "source_revision"),
        bundle_root=root,
        repository_source_path=repository_source_path,
        code_state_policy=code_state_policy,
        coding_tasks=coding_tasks,
        authoritative_guards=guards,
        evaluation_invocation_plan=EvaluationInvocationPlan.sequential(guards),
        candidate_python_path=candidate_python_path,
    )


def _candidate_python_path(
    manifest: dict[str, Any],
    *,
    repository_source: Path,
) -> PurePosixPath:
    raw_path = manifest.get("candidate_python_path", ".")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise RepositoryScenarioValidationError("candidate_python_path must be a non-empty string")
    path = (
        PurePosixPath(".")
        if raw_path == "."
        else MANIFEST.relative_path(raw_path, "candidate_python_path")
    )
    resolved = (repository_source / Path(*path.parts)).resolve()
    if not resolved.is_relative_to(repository_source) or not resolved.is_dir():
        raise RepositoryScenarioValidationError(
            "candidate_python_path must name a directory inside repository_source_path"
        )
    return path


def _load_coding_tasks(
    root: Path,
    raw_tasks: list[Any],
    *,
    schema_version: int,
) -> tuple[CodingTask, ...]:
    if not raw_tasks:
        raise RepositoryScenarioValidationError("coding_tasks must not be empty")
    tasks: list[CodingTask] = []
    seen_ids: set[str] = set()
    for index, raw_task in enumerate(raw_tasks, start=1):
        task = MANIFEST.mapping(raw_task, f"coding_tasks[{index - 1}]")
        coding_task_id = MANIFEST.required_identifier(task, "coding_task_id")
        if coding_task_id in seen_ids:
            raise RepositoryScenarioValidationError(f"duplicate coding_task_id: {coding_task_id}")
        seen_ids.add(coding_task_id)
        position = MANIFEST.required_positive_int(task, "position")
        if position != index:
            raise RepositoryScenarioValidationError(
                "coding_tasks positions must be consecutive and manifest-ordered from 1"
            )
        specification_path = MANIFEST.relative_path(
            MANIFEST.required_string(task, "specification_path"), "specification_path"
        )
        if not specification_path.is_relative_to(PurePosixPath("public/coding_tasks")):
            raise RepositoryScenarioValidationError(
                "specification_path must stay under public/coding_tasks"
            )
        specification_file = _resolve_existing(root, specification_path, "specification_path")
        if not specification_file.is_file():
            raise RepositoryScenarioValidationError("specification_path must name a file")
        reference_solution_path = _optional_reference_solution_path(root, task)
        repository_source = _optional_task_repository_source(
            root,
            task,
            schema_version=schema_version,
        )
        tasks.append(
            CodingTask(
                coding_task_id=coding_task_id,
                position=position,
                specification_path=specification_path,
                specification=specification_file.read_text(encoding="utf-8"),
                reference_solution_path=reference_solution_path,
                repository_source=repository_source,
            )
        )
    return tuple(tasks)


def _optional_reference_solution_path(root: Path, task: dict[str, Any]) -> PurePosixPath | None:
    raw_path = task.get("reference_solution_path")
    if raw_path is None:
        return None
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise RepositoryScenarioValidationError(
            "reference_solution_path must be a non-empty string"
        )
    path = MANIFEST.relative_path(raw_path, "reference_solution_path")
    if not path.is_relative_to(PurePosixPath("private/reference_solutions")):
        raise RepositoryScenarioValidationError(
            "reference_solution_path must stay under private/reference_solutions"
        )
    solution = _resolve_existing(root, path, "reference_solution_path")
    if not solution.is_dir() or not any(candidate.is_file() for candidate in solution.rglob("*")):
        raise RepositoryScenarioValidationError(
            "reference_solution_path must name a non-empty directory"
        )
    return path


def _optional_task_repository_source(
    root: Path,
    task: dict[str, Any],
    *,
    schema_version: int,
) -> TaskRepositorySource | None:
    raw_source = task.get("repository_source")
    if raw_source is None:
        return None
    if schema_version < 2:
        raise RepositoryScenarioValidationError(
            "task repository_source requires scenario schema_version 2"
        )
    source = MANIFEST.mapping(raw_source, "repository_source")
    bundle_path = MANIFEST.relative_path(
        MANIFEST.required_string(source, "bundle_path"),
        "repository_source.bundle_path",
    )
    required_root = PurePosixPath("private/repository_bundles")
    if not bundle_path.is_relative_to(required_root):
        raise RepositoryScenarioValidationError(
            f"repository_source.bundle_path must stay under {required_root}"
        )
    bundle = _resolve_existing(root, bundle_path, "repository_source.bundle_path")
    if not bundle.is_file():
        raise RepositoryScenarioValidationError(
            "repository_source.bundle_path must name a regular file"
        )
    expected_hash = MANIFEST.required_sha256(source, "content_sha256")
    actual_hash = hashlib.sha256(bundle.read_bytes()).hexdigest()
    if not hmac.compare_digest(actual_hash, expected_hash):
        raise RepositoryScenarioValidationError(
            "repository bundle content hash mismatch: "
            f"expected {expected_hash}, got {actual_hash}"
        )
    revision = _git_revision(source, "revision")
    upstream_revision = _git_revision(source, "upstream_revision")
    return TaskRepositorySource(
        bundle_path=bundle_path,
        content_sha256=expected_hash,
        revision=revision,
        upstream_revision=upstream_revision,
    )


def _git_revision(mapping: dict[str, Any], key: str) -> str:
    value = MANIFEST.required_string(mapping, key)
    if len(value) != 40 or any(character not in "0123456789abcdef" for character in value):
        raise RepositoryScenarioValidationError(
            f"repository_source.{key} must be a 40-character lowercase Git object id"
        )
    return value


def _load_guards(
    root: Path,
    repository_source: Path,
    raw_guards: list[Any],
    *,
    valid_task_positions: frozenset[int],
    schema_version: int,
) -> tuple[AuthoritativeGuardDescriptor, ...]:
    if not raw_guards:
        raise RepositoryScenarioValidationError("authoritative_guards must not be empty")
    guards: list[AuthoritativeGuardDescriptor] = []
    seen_ids: set[str] = set()
    seen_mounts: set[PurePosixPath] = set()
    for index, raw_guard in enumerate(raw_guards):
        guard = MANIFEST.mapping(raw_guard, f"authoritative_guards[{index}]")
        guard_id = MANIFEST.required_identifier(guard, "guard_id")
        if guard_id in seen_ids:
            raise RepositoryScenarioValidationError(f"duplicate guard_id: {guard_id}")
        seen_ids.add(guard_id)
        visibility = MANIFEST.enum_value(
            GuardVisibility, MANIFEST.required_string(guard, "visibility"), "visibility"
        )
        source_path = MANIFEST.relative_path(
            MANIFEST.required_string(guard, "source_path"), "source_path"
        )
        required_root = PurePosixPath(
            "public/visible_guards"
            if visibility is GuardVisibility.VISIBLE
            else "private/hidden_tests"
        )
        if not source_path.is_relative_to(required_root):
            raise RepositoryScenarioValidationError(
                f"{visibility.value} guard source_path must stay under {required_root}"
            )
        source = _resolve_existing(root, source_path, "source_path")
        if not source.is_file():
            raise RepositoryScenarioValidationError("guard source_path must name a regular file")
        if source.is_relative_to(repository_source):
            raise RepositoryScenarioValidationError(
                "writable candidate repository files cannot be authoritative guards"
            )
        expected_hash = MANIFEST.required_sha256(guard, "content_sha256")
        actual_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        if not hmac.compare_digest(actual_hash, expected_hash):
            raise RepositoryScenarioValidationError(
                f"guard {guard_id} content hash mismatch: "
                f"expected {expected_hash}, got {actual_hash}"
            )
        mount_path = MANIFEST.absolute_sandbox_path(
            MANIFEST.required_string(guard, "evaluator_mount_path"),
            "evaluator_mount_path",
        )
        if mount_path in seen_mounts:
            raise RepositoryScenarioValidationError(f"duplicate evaluator_mount_path: {mount_path}")
        seen_mounts.add(mount_path)
        active_task_positions = _optional_active_task_positions(guard, guard_id)
        try:
            descriptor = AuthoritativeGuardDescriptor(
                guard_id=guard_id,
                visibility=visibility,
                source_path=source_path,
                content_sha256=expected_hash,
                evaluator_mount_path=mount_path,
                selector=MANIFEST.required_string(guard, "selector"),
                role=MANIFEST.enum_value(
                    GuardRole,
                    MANIFEST.required_string(guard, "role"),
                    f"guard {guard_id} role",
                ),
                flaky_policy=MANIFEST.enum_value(
                    FlakyPolicy,
                    MANIFEST.required_string(guard, "flaky_policy"),
                    f"guard {guard_id} flaky_policy",
                ),
                expected_phase=MANIFEST.enum_value(
                    ExpectedEvaluationPhase,
                    MANIFEST.required_string(guard, "expected_phase"),
                    f"guard {guard_id} expected_phase",
                ),
                active_task_positions=active_task_positions,
                repository_test=_optional_repository_test_plan(
                    guard,
                    guard_id=guard_id,
                    visibility=visibility,
                    schema_version=schema_version,
                    source=source,
                ),
            )
        except ValueError as error:
            raise RepositoryScenarioValidationError(f"guard {guard_id} {error}") from error
        if active_task_positions is not None:
            unknown_positions = set(active_task_positions).difference(valid_task_positions)
            if unknown_positions:
                rendered = ", ".join(str(position) for position in sorted(unknown_positions))
                raise RepositoryScenarioValidationError(
                    f"guard {guard_id} active_task_positions reference unknown "
                    f"CodingTask positions: {rendered}"
                )
            expected_positions = tuple(
                range(active_task_positions[0], active_task_positions[-1] + 1)
            )
            if active_task_positions != expected_positions:
                raise RepositoryScenarioValidationError(
                    f"guard {guard_id} active_task_positions must be contiguous"
                )
        guards.append(descriptor)
    return tuple(guards)


def _optional_repository_test_plan(
    guard: dict[str, Any],
    *,
    guard_id: str,
    visibility: GuardVisibility,
    schema_version: int,
    source: Path,
) -> RepositoryTestPlan | None:
    raw_plan = guard.get("repository_test")
    if raw_plan is None:
        return None
    if schema_version < 2:
        raise RepositoryScenarioValidationError(
            f"guard {guard_id} repository_test requires scenario schema_version 2"
        )
    if visibility is not GuardVisibility.HIDDEN:
        raise RepositoryScenarioValidationError(
            f"guard {guard_id} repository_test must be hidden"
        )
    plan = MANIFEST.mapping(raw_plan, f"guard {guard_id} repository_test")
    try:
        runner = MANIFEST.enum_value(
            RepositoryTestRunner,
            MANIFEST.required_string(plan, "runner"),
            f"guard {guard_id} repository_test.runner",
        )
        test_file_paths = ()
        if runner is RepositoryTestRunner.SWEBENCH_PYTEST:
            test_paths = [
                path
                for path in repository_test_patch_result_paths(
                    source.read_text(encoding="utf-8")
                )
                if path.suffix == ".py"
            ]
            selectors = (
                *_string_tuple(
                    MANIFEST.required_list(plan, "fail_to_pass"),
                    f"guard {guard_id} repository_test.fail_to_pass",
                ),
                *_string_tuple(
                    MANIFEST.required_list(plan, "pass_to_pass"),
                    f"guard {guard_id} repository_test.pass_to_pass",
                ),
            )
            for selector in selectors:
                raw_path = selector.split("::", 1)[0]
                if not raw_path.endswith(".py"):
                    continue
                selector_path = MANIFEST.relative_path(
                    raw_path,
                    f"guard {guard_id} repository_test selector path",
                )
                if not is_repository_test_path(selector_path):
                    raise ValueError(
                        "repository test selector path must identify a Python test file"
                    )
                if selector_path not in test_paths:
                    test_paths.append(selector_path)
            test_file_paths = tuple(test_paths)
            if not test_file_paths:
                raise ValueError("repository test patch has no Python test targets")
        return RepositoryTestPlan(
            runner=runner,
            fail_to_pass=_string_tuple(
                MANIFEST.required_list(plan, "fail_to_pass"),
                f"guard {guard_id} repository_test.fail_to_pass",
            ),
            pass_to_pass=_string_tuple(
                MANIFEST.required_list(plan, "pass_to_pass"),
                f"guard {guard_id} repository_test.pass_to_pass",
            ),
            test_file_paths=test_file_paths,
        )
    except (OSError, RepositoryTestPatchError, ValueError) as error:
        raise RepositoryScenarioValidationError(f"guard {guard_id} {error}") from error


def _string_tuple(values: list[Any], name: str) -> tuple[str, ...]:
    if any(not isinstance(value, str) for value in values):
        raise RepositoryScenarioValidationError(f"{name} must contain only strings")
    return tuple(values)


def _optional_active_task_positions(guard: dict[str, Any], guard_id: str) -> tuple[int, ...] | None:
    raw_positions = guard.get("active_task_positions")
    if raw_positions is None:
        return None
    if not isinstance(raw_positions, list):
        raise RepositoryScenarioValidationError(
            f"guard {guard_id} active_task_positions must be a list"
        )
    return tuple(raw_positions)


def _resolve_existing(root: Path, path: PurePosixPath, name: str) -> Path:
    resolved = (root / Path(*path.parts)).resolve()
    if not resolved.is_relative_to(root):
        raise RepositoryScenarioValidationError(f"{name} escapes the scenario bundle")
    if not resolved.exists():
        raise RepositoryScenarioValidationError(f"{name} does not exist: {path}")
    return resolved
