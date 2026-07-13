from __future__ import annotations

import hashlib
import shutil
import subprocess
import time
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.execution.docker import (
    DockerExecutionEnvironment,
    DockerExecutionError,
)
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationInvocationPlan,
    EvaluationPhase,
    EvaluationPhaseRequest,
)
from agent_memory_lab.models.evaluation import TestOutcome as ObservationOutcome
from agent_memory_lab.models.execution import (
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy

PYTEST_IMAGE = "swe-chain:pytest-8.3.5"


def docker_is_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    return (
        subprocess.run(
            ["docker", "image", "inspect", PYTEST_IMAGE],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
    )


pytestmark = pytest.mark.skipif(not docker_is_ready(), reason="cached pytest Docker image absent")


def deadlines(*, invocation: int = 2, phase: int = 6) -> PhaseDeadlinePolicy:
    return PhaseDeadlinePolicy(2, 2, invocation, phase, 2, 2, 2, 2)


def descriptor(
    root: Path,
    *,
    guard_id: str,
    visibility: GuardVisibility,
    source: str,
) -> AuthoritativeGuardDescriptor:
    relative = (
        PurePosixPath(
            "public/visible_guards"
            if visibility is GuardVisibility.VISIBLE
            else "private/hidden_tests"
        )
        / f"test_{guard_id.replace('-', '_')}.py"
    )
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return AuthoritativeGuardDescriptor(
        guard_id=guard_id,
        visibility=visibility,
        source_path=relative,
        content_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        evaluator_mount_path=PurePosixPath("/authoritative") / visibility.value / path.name,
        selector=f"{path.name}::test_guard",
        role=GuardRole.BOTH,
        flaky_policy=FlakyPolicy.STABLE,
        expected_phase=ExpectedEvaluationPhase.ALL_SNAPSHOTS,
    )


def evaluate(
    environment: DockerExecutionEnvironment,
    candidate: Path,
    scenario: Path,
    guards: tuple[AuthoritativeGuardDescriptor, ...],
    policy: PhaseDeadlinePolicy,
):
    return environment.run_evaluation_phase(
        EvaluationPhaseRequest(
            snapshot_id="attempt-1",
            phase=EvaluationPhase.ATTEMPT,
            task_position=1,
            attempt_number=1,
            candidate_snapshot=candidate,
            scenario_bundle_root=scenario,
            authoritative_guards=guards,
            invocation_plan=EvaluationInvocationPlan.sequential(guards),
            phase_deadline_policy=policy,
        )
    )


def test_pristine_guard_overlay_ignores_candidate_controlled_test_tampering(
    tmp_path: Path,
) -> None:
    scenario = tmp_path / "scenario"
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "product.py").write_text("answer = 0\n", encoding="utf-8")
    (candidate / "test_authority.py").write_text(
        "def test_guard():\n    assert True\n", encoding="utf-8"
    )
    guard = descriptor(
        scenario,
        guard_id="authority",
        visibility=GuardVisibility.VISIBLE,
        source="from product import answer\n\ndef test_guard():\n    assert answer == 42\n",
    )
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    )

    result = evaluate(environment, candidate, scenario, (guard,), deadlines(phase=4))

    assert result.guard_assets_verified is True
    assert result.snapshot.observations[0].outcome is ObservationOutcome.FAIL
    assert result.passed is False


def test_candidate_timeout_is_typed_and_hidden_partition_still_runs(tmp_path: Path) -> None:
    scenario = tmp_path / "scenario"
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "slow_product.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    visible = descriptor(
        scenario,
        guard_id="slow-visible",
        visibility=GuardVisibility.VISIBLE,
        source="import slow_product\n\ndef test_guard():\n    assert True\n",
    )
    hidden = descriptor(
        scenario,
        guard_id="fast-hidden",
        visibility=GuardVisibility.HIDDEN,
        source="def test_guard():\n    assert True\n",
    )
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    )

    result = evaluate(
        environment, candidate, scenario, (visible, hidden), deadlines(invocation=1, phase=4)
    )

    assert [observation.outcome for observation in result.snapshot.observations] == [
        ObservationOutcome.TIMEOUT,
        ObservationOutcome.PASS,
    ]
    assert result.snapshot.observations[0].attribution is EvaluationAttribution.CANDIDATE
    assert result.evaluator_containers_removed is True


def test_finalization_transport_has_readonly_candidate_and_no_network(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    product = candidate / "product.py"
    product.write_text("answer = 42\n", encoding="utf-8")
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(OpenCodingTaskEnvironmentRequest(candidate))

    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass
    with environment.finalization_phase(
        OpenFinalizationPhaseRequest("task-1", deadlines())
    ) as transport:
        write = transport.execute_agent_process(
            AgentProcessRequest(
                ("python", "-c", "from pathlib import Path; Path('product.py').write_text('bad')")
            )
        )
        network = transport.execute_agent_process(
            AgentProcessRequest(
                (
                    "python",
                    "-c",
                    "import socket; socket.create_connection(('1.1.1.1', 80), timeout=.2)",
                )
            )
        )
    environment.close()

    assert write.exit_code != 0
    assert network.exit_code != 0
    assert product.read_text(encoding="utf-8") == "answer = 42\n"


def test_agent_phase_freezes_background_writers_before_snapshot(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    product = candidate / "product.py"
    product.write_text("answer = 42\n", encoding="utf-8")
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(OpenCodingTaskEnvironmentRequest(candidate))

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ) as transport:
            spawned = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "sh",
                        "-c",
                        "(sleep 1; printf bad > product.py) >/dev/null 2>&1 &",
                    )
                )
            )
        assert spawned.exit_code == 0
        with pytest.raises(DockerExecutionError, match="revoking"):
            transport.execute_agent_process(AgentProcessRequest(("python", "-V")))
        time.sleep(1.2)
        assert product.read_text(encoding="utf-8") == "answer = 42\n"
    finally:
        environment.close()
