from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
    RepositoryTestPlan,
    RepositoryTestRunner,
)
from agent_memory_lab.models.evaluation import EvaluationPartition


def _guard(runner: RepositoryTestRunner) -> AuthoritativeGuardDescriptor:
    return AuthoritativeGuardDescriptor(
        guard_id="task-tests",
        visibility=GuardVisibility.HIDDEN,
        source_path=PurePosixPath("private/hidden_tests/task.patch"),
        content_sha256="0" * 64,
        evaluator_mount_path=PurePosixPath("/authoritative/hidden/task.patch"),
        selector="task.patch",
        role=GuardRole.BOTH,
        flaky_policy=FlakyPolicy.STABLE,
        expected_phase=ExpectedEvaluationPhase.ALL_SNAPSHOTS,
        repository_test=RepositoryTestPlan(
            runner=runner,
            fail_to_pass=("tests/test_feature.py::test_feature",),
            pass_to_pass=("tests/test_feature.py::test_regression",),
        ),
    )


def test_swebench_pytest_arguments_are_shell_free_and_bounded() -> None:
    arguments = SWEBenchEvaluator().build_process_arguments(
        _guard(RepositoryTestRunner.SWEBENCH_PYTEST)
    )

    assert arguments == (
        "python",
        "-m",
        "pytest",
        "-q",
        "--no-header",
        "-p",
        "no:cacheprovider",
        "tests/test_feature.py::test_feature",
        "tests/test_feature.py::test_regression",
    )


def test_swebench_pytest_selects_target_and_regression_partitions_independently() -> None:
    evaluator = SWEBenchEvaluator()
    guard = _guard(RepositoryTestRunner.SWEBENCH_PYTEST)

    target = evaluator.build_process_arguments(
        guard,
        partition=EvaluationPartition.TARGET,
    )
    regression = evaluator.build_process_arguments(
        guard,
        partition=EvaluationPartition.REGRESSION,
    )

    assert target[-1:] == ("tests/test_feature.py::test_feature",)
    assert "tests/test_feature.py::test_regression" not in target
    assert regression[-1:] == ("tests/test_feature.py::test_regression",)
    assert "tests/test_feature.py::test_feature" not in regression


def test_swebench_pytest_uses_patch_paths_and_k_for_bare_names() -> None:
    base = _guard(RepositoryTestRunner.SWEBENCH_PYTEST)
    guard = AuthoritativeGuardDescriptor(
        guard_id=base.guard_id,
        visibility=base.visibility,
        source_path=base.source_path,
        content_sha256=base.content_sha256,
        evaluator_mount_path=base.evaluator_mount_path,
        selector=base.selector,
        role=base.role,
        flaky_policy=base.flaky_policy,
        expected_phase=base.expected_phase,
        repository_test=RepositoryTestPlan(
            runner=RepositoryTestRunner.SWEBENCH_PYTEST,
            fail_to_pass=("test_feature",),
            pass_to_pass=("tests/test_regression.py::test_regression[param]",),
            test_file_paths=(
                PurePosixPath("tests/test_feature.py"),
                PurePosixPath("tests/test_regression.py"),
            ),
        ),
    )

    arguments = SWEBenchEvaluator().build_process_arguments(guard)

    assert arguments[-4:] == (
        "tests/test_feature.py",
        "tests/test_regression.py::test_regression[param]",
        "-k",
        "test_feature or test_regression",
    )


def test_swebench_pytest_partial_parameter_ids_select_the_complete_function() -> None:
    base = _guard(RepositoryTestRunner.SWEBENCH_PYTEST)
    guard = AuthoritativeGuardDescriptor(
        guard_id=base.guard_id,
        visibility=base.visibility,
        source_path=base.source_path,
        content_sha256=base.content_sha256,
        evaluator_mount_path=base.evaluator_mount_path,
        selector=base.selector,
        role=base.role,
        flaky_policy=base.flaky_policy,
        expected_phase=base.expected_phase,
        repository_test=RepositoryTestPlan(
            runner=RepositoryTestRunner.SWEBENCH_PYTEST,
            fail_to_pass=("tests/test_ast.py::test_unparse[(1,",),
            pass_to_pass=("tests/test_ast.py::test_unparse[+",),
            test_file_paths=(PurePosixPath("tests/fixtures/helper.py"),),
        ),
    )

    arguments = SWEBenchEvaluator().build_process_arguments(guard)

    assert "tests/fixtures/helper.py" not in arguments
    assert arguments[-1:] == (
        "tests/test_ast.py::test_unparse",
    )


def test_swebench_pytest_preserves_a_complete_parameterized_node_id() -> None:
    base = _guard(RepositoryTestRunner.SWEBENCH_PYTEST)
    guard = AuthoritativeGuardDescriptor(
        guard_id=base.guard_id,
        visibility=base.visibility,
        source_path=base.source_path,
        content_sha256=base.content_sha256,
        evaluator_mount_path=base.evaluator_mount_path,
        selector=base.selector,
        role=base.role,
        flaky_policy=base.flaky_policy,
        expected_phase=base.expected_phase,
        repository_test=RepositoryTestPlan(
            runner=RepositoryTestRunner.SWEBENCH_PYTEST,
            fail_to_pass=("tests/test_ast.py::test_unparse[value-with-dash]",),
            pass_to_pass=(),
        ),
    )

    arguments = SWEBenchEvaluator().build_process_arguments(guard)

    assert arguments[-1] == "tests/test_ast.py::test_unparse[value-with-dash]"
    assert "-k" not in arguments


def test_swebench_pytest_preserves_a_valid_class_node_id() -> None:
    base = _guard(RepositoryTestRunner.SWEBENCH_PYTEST)
    guard = AuthoritativeGuardDescriptor(
        guard_id=base.guard_id,
        visibility=base.visibility,
        source_path=base.source_path,
        content_sha256=base.content_sha256,
        evaluator_mount_path=base.evaluator_mount_path,
        selector=base.selector,
        role=base.role,
        flaky_policy=base.flaky_policy,
        expected_phase=base.expected_phase,
        repository_test=RepositoryTestPlan(
            runner=RepositoryTestRunner.SWEBENCH_PYTEST,
            fail_to_pass=("tests/test_domain.py::TestDomain::test_value[param]",),
            pass_to_pass=(),
        ),
    )

    arguments = SWEBenchEvaluator().build_process_arguments(guard)

    assert arguments[-1] == "tests/test_domain.py::TestDomain::test_value[param]"


@pytest.mark.parametrize("marker", ("context", "having"))
def test_swebench_pytest_strips_known_swe_context_pseudo_node_markers(
    marker: str,
) -> None:
    base = _guard(RepositoryTestRunner.SWEBENCH_PYTEST)
    guard = AuthoritativeGuardDescriptor(
        guard_id=base.guard_id,
        visibility=base.visibility,
        source_path=base.source_path,
        content_sha256=base.content_sha256,
        evaluator_mount_path=base.evaluator_mount_path,
        selector=base.selector,
        role=base.role,
        flaky_policy=base.flaky_policy,
        expected_phase=base.expected_phase,
        repository_test=RepositoryTestPlan(
            runner=RepositoryTestRunner.SWEBENCH_PYTEST,
            fail_to_pass=(f"tests/test_domain.py::{marker}::test_value",),
            pass_to_pass=(),
        ),
    )

    arguments = SWEBenchEvaluator().build_process_arguments(guard)

    assert arguments[-1] == "tests/test_domain.py::test_value"

def test_swebench_django_arguments_normalize_upstream_test_names() -> None:
    guard = _guard(RepositoryTestRunner.SWEBENCH_DJANGO)

    arguments = SWEBenchEvaluator().build_process_arguments(guard)

    assert arguments == (
        "python",
        "tests/runtests.py",
        "--settings=test_sqlite",
        "--parallel=1",
        "-v",
        "1",
        "test_feature.test_feature",
        "test_feature.test_regression",
    )


def test_swebench_evaluator_rejects_a_plain_pytest_guard() -> None:
    guard = _guard(RepositoryTestRunner.SWEBENCH_PYTEST)
    guard = AuthoritativeGuardDescriptor(
        guard_id=guard.guard_id,
        visibility=guard.visibility,
        source_path=guard.source_path,
        content_sha256=guard.content_sha256,
        evaluator_mount_path=guard.evaluator_mount_path,
        selector=guard.selector,
        role=guard.role,
        flaky_policy=guard.flaky_policy,
        expected_phase=guard.expected_phase,
    )

    with pytest.raises(ValueError, match="repository_test"):
        SWEBenchEvaluator().build_process_arguments(guard)
