"""Qualifier cleanup stays independent of the inherited evaluator tracker."""

import json
from pathlib import Path, PurePosixPath
import subprocess
from types import SimpleNamespace

import pytest

from agent_memory_lab.implementations.execution.docker import EvaluatorResourceProfile
from tests.unit.test_docker_evaluation_control_plane import (
    PartitionRecordingEvaluator, evaluation_request,
)
from tools.rsi_memory_study import qualify


class FakeDocker:
    def __init__(self, *, fail_start=False, fail_remove=False):
        self.calls, self.owner = [], None
        self.fail_start, self.fail_remove = fail_start, fail_remove

    def __call__(self, arguments, timeout):
        self.calls.append(tuple(arguments))
        operation = arguments[1]
        if operation == "create":
            labels = [arguments[i + 1] for i, value in enumerate(arguments[:-1]) if value == "--label"]
            self.owner = next((label.split("=", 1)[1] for label in labels
                               if label.startswith("agent-memory-lab.rsi-baseline-owner=")), None)
            return subprocess.CompletedProcess(arguments, 0, "a" * 64 + "\n", "")
        if operation == "start" and self.fail_start:
            raise ValueError("private evaluator output must never enter an artifact")
        if operation in ("start", "wait"):
            return subprocess.CompletedProcess(arguments, 0, "0\n", "")
        if operation == "logs":
            return subprocess.CompletedProcess(arguments, 0, "1 passed\n", "")
        if operation == "rm":
            return subprocess.CompletedProcess(arguments, 1 if self.fail_remove else 0,
                                               "", "private cleanup detail" if self.fail_remove else "")
        raise AssertionError("unexpected synthetic Docker command")


def _install_baseline_fixture(monkeypatch, tmp_path, docker):
    request = evaluation_request(tmp_path / "fixture")
    source = SimpleNamespace(revision="synthetic-baseline", bundle_path=PurePosixPath("public/repo.bundle"))
    scenario = SimpleNamespace(
        bundle_root=request.scenario_bundle_root,
        coding_tasks=(SimpleNamespace(repository_source=source),),
        learning_evaluation_invocation_plan_for_task=lambda position: request.invocation_plan,
        guards_for_task=lambda position: request.authoritative_guards,
        candidate_python_path=PurePosixPath("."),
    )
    route = SimpleNamespace(image=SimpleNamespace(image_reference="synthetic-evaluator",
        image_content_id="sha256:" + "b" * 64), resources=EvaluatorResourceProfile())
    catalog = SimpleNamespace(routes=(route,), content_sha256="c" * 64,
        evaluator_id="synthetic-evaluator", configuration_sha256="d" * 64)
    runtime = SimpleNamespace(execution_environment_runtime=SimpleNamespace(
        construction_spec=SimpleNamespace(evaluator=SimpleNamespace(catalog=catalog))))
    monkeypatch.setattr(qualify, "load_probe_task", lambda *args: scenario)
    monkeypatch.setattr(qualify, "load_frozen_learning_runtime", lambda: runtime)
    monkeypatch.setattr(qualify, "project_probe_catalog", lambda *args: catalog)
    monkeypatch.setattr(qualify, "probe_task_content_sha256", lambda scenario: "e" * 64)
    monkeypatch.setattr(qualify, "SWEBenchEvaluator", PartitionRecordingEvaluator)
    monkeypatch.setattr(qualify, "_subprocess_runner", docker)
    def git(arguments, **kwargs):
        assert arguments[0] == "git"
        if arguments[1] == "clone":
            Path(arguments[-1]).mkdir()
        return subprocess.CompletedProcess(arguments, 0, "", "")
    monkeypatch.setattr(qualify.subprocess, "run", git)


@pytest.mark.parametrize("fail_remove", [False, True])
def test_create_success_start_exception_always_cleans_owned_id_and_records_safe_failure(
    tmp_path, monkeypatch, fail_remove,
):
    docker = FakeDocker(fail_start=True, fail_remove=fail_remove)
    _install_baseline_fixture(monkeypatch, tmp_path, docker)
    output = tmp_path / "baseline"
    with pytest.raises(RuntimeError, match="baseline qualification") as raised:
        qualify.qualify_task("scenario", "task", output)
    artifact = (output / "result.json").read_text()
    result = json.loads(artifact)
    assert result["status"] == "infrastructure_failed"
    assert result["exception_type"] == "ValueError"
    assert result["partition_statuses"] == {}
    assert result["owned_cleanup_proven"] is (not fail_remove)
    assert result["evaluator_containers_removed"] is (not fail_remove)
    assert result["evaluator_quiescent"] is (not fail_remove)
    assert [call[-1] for call in docker.calls if call[1] == "rm"] == ["a" * 64]
    assert docker.owner.startswith("rsi-baseline-")
    assert "private" not in artifact
    assert "private" not in str(raised.value)


def test_normal_qualification_does_not_repeat_proven_removal(tmp_path, monkeypatch):
    docker = FakeDocker()
    _install_baseline_fixture(monkeypatch, tmp_path, docker)
    result = qualify.qualify_task("scenario", "task", tmp_path / "baseline")
    assert result["status"] == "completed"
    assert result["exception_type"] is None
    assert result["owned_cleanup_proven"] is True
    assert len([call for call in docker.calls if call[1] == "rm"]) == 1


@pytest.mark.parametrize("owner_matches", [False, True])
def test_uncertain_create_name_requires_owner_label_before_removal(owner_matches):
    calls = []
    identity = "rsi-baseline-synthetic"
    def runner(arguments, timeout):
        calls.append(tuple(arguments))
        if arguments[1] == "create":
            raise subprocess.TimeoutExpired(arguments, timeout)
        if arguments[1] == "inspect":
            owner = identity if owner_matches else "unrelated-owner"
            return subprocess.CompletedProcess(arguments, 0, json.dumps(owner) + " " + "a" * 64, "")
        if arguments[1] == "rm":
            return subprocess.CompletedProcess(arguments, 0, "", "")
        raise AssertionError("unexpected command")
    owned = qualify._OwnedEvaluatorCommands(runner, identity)
    with pytest.raises(subprocess.TimeoutExpired):
        owned(("docker", "create", "--name", "agent-memory-lab-evaluator-" + "f" * 32,
               "--network", "none", "synthetic-image"), 1)
    owned.cleanup()
    assert owned.cleanup_proven is owner_matches
    assert [call[-1] for call in calls if call[1] == "rm"] == (["a" * 64] if owner_matches else [])


def test_cleanup_rejects_unregistered_container_identity():
    calls = []
    owned = qualify._OwnedEvaluatorCommands(lambda *args: calls.append(args), "rsi-baseline-synthetic")
    with pytest.raises(ValueError, match="only its own"):
        owned(("docker", "rm", "-f", "unrelated-container"), 1)
    assert calls == []
