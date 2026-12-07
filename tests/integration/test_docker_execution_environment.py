from __future__ import annotations

import hashlib
import shutil
import stat
import subprocess
import time
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.implementations.agents.codex.renderer import CodexAgentSetupRenderer
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.execution.docker import (
    DockerExecutionEnvironment,
    DockerExecutionError,
)
from agent_memory_lab.interfaces.execution_environment import AgentPhaseDeadlineExceeded
from agent_memory_lab.memory.filesystem_contributions import (
    FilesystemContributionContext,
    create_filesystem_memory_setup_manager,
)
from agent_memory_lab.memory.state_store import RunMemoryStateStore
from agent_memory_lab.models.agent import AgentCapability, AgentProcessRequest
from agent_memory_lab.models.agent_setup import SkillBundle
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    CodeStatePolicy,
    CodingTask,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
    RepositoryScenario,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationInvocationPlan,
    EvaluationPhase,
    EvaluationPhaseRequest,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.execution import (
    AgentPhaseExitReason,
    AttemptGrantState,
    HarnessMemoryMountBinding,
    HarnessSourceFileSeal,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.memory import (
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryAuditPolicy,
    MemoryCleanupStatus,
    MemorySetupPlan,
    MemoryStateMount,
    MemoryStatePathPolicy,
    MemoryStateScope,
)
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.workspace import WorkspaceManager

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


def deadlines(
    *,
    invocation: int = 2,
    phase: int = 6,
    environment: int = 2,
) -> PhaseDeadlinePolicy:
    return PhaseDeadlinePolicy(2, 2, invocation, phase, 2, 2, 2, environment)


def resolved_policies(
    *,
    attempt_policy: AttemptPolicy | None = None,
    phase_deadline_policy: PhaseDeadlinePolicy | None = None,
) -> ResolvedPolicies:
    attempt_policy = attempt_policy or AttemptPolicy(1, 5)
    phase_deadline_policy = phase_deadline_policy or deadlines()
    return ResolvedPolicies(
        attempt_policy,
        phase_deadline_policy,
        FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        attempt_policy,
        phase_deadline_policy,
        PolicySource.SUITE_CANONICAL,
        True,
        True,
    )


def coding_task_request(
    candidate: Path,
    *,
    visible_guard_root: Path | None = None,
    attempt_policy: AttemptPolicy | None = None,
    phase_deadline_policy: PhaseDeadlinePolicy | None = None,
    memory_mount_bindings: tuple[HarnessMemoryMountBinding, ...] = (),
) -> OpenCodingTaskEnvironmentRequest:
    return OpenCodingTaskEnvironmentRequest(
        candidate_source=candidate,
        task_position=1,
        policy_resolution_id="policy-1",
        policies=resolved_policies(
            attempt_policy=attempt_policy,
            phase_deadline_policy=phase_deadline_policy,
        ),
        visible_guard_root=visible_guard_root,
        memory_mount_bindings=memory_mount_bindings,
    )


def finalization_request() -> OpenFinalizationPhaseRequest:
    return OpenFinalizationPhaseRequest(
        "task-1",
        1,
        "policy-1",
        resolved_policies(),
    )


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
            policy_resolution_id="policy-1",
            policies=resolved_policies(phase_deadline_policy=policy),
        )
    ).result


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

    # Keep the 30-second candidate hang distinct from Docker create/start
    # latency so the second partition tests continuation, not daemon speed.
    result = evaluate(
        environment,
        candidate,
        scenario,
        (visible, hidden),
        deadlines(invocation=10, phase=25),
    )

    assert [observation.outcome for observation in result.snapshot.observations] == [
        ObservationOutcome.TIMEOUT,
        ObservationOutcome.PASS,
    ]
    assert result.snapshot.observations[0].attribution is EvaluationAttribution.CANDIDATE
    assert result.evaluator_containers_removed is True


def test_candidate_collection_timeout_is_typed_and_hidden_partition_still_runs(
    tmp_path: Path,
) -> None:
    scenario = tmp_path / "scenario"
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "slow_product.py").write_text(
        "import time\n\ndef block_collection():\n    time.sleep(30)\n",
        encoding="utf-8",
    )
    visible = descriptor(
        scenario,
        guard_id="slow-collection-visible",
        visibility=GuardVisibility.VISIBLE,
        source=(
            "import slow_product\n\n"
            "def pytest_generate_tests(metafunc):\n"
            "    slow_product.block_collection()\n\n"
            "def test_guard():\n"
            "    assert True\n"
        ),
    )
    hidden = descriptor(
        scenario,
        guard_id="fast-hidden-after-collection-timeout",
        visibility=GuardVisibility.HIDDEN,
        source="def test_guard():\n    assert True\n",
    )
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    )

    # Keep the 30-second candidate hang distinct from Docker create/start
    # latency so the second partition tests continuation, not daemon speed.
    result = evaluate(
        environment,
        candidate,
        scenario,
        (visible, hidden),
        deadlines(invocation=10, phase=25),
    )

    assert [observation.outcome for observation in result.snapshot.observations] == [
        ObservationOutcome.TIMEOUT,
        ObservationOutcome.PASS,
    ]
    assert result.snapshot.observations[0].attribution is EvaluationAttribution.CANDIDATE
    assert result.evaluator_containers_removed is True


def test_candidate_test_invocation_timeout_is_typed_and_hidden_partition_still_runs(
    tmp_path: Path,
) -> None:
    scenario = tmp_path / "scenario"
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "slow_product.py").write_text(
        "import time\n\ndef block_test_invocation():\n    time.sleep(30)\n",
        encoding="utf-8",
    )
    visible = descriptor(
        scenario,
        guard_id="slow-test-invocation-visible",
        visibility=GuardVisibility.VISIBLE,
        source=(
            "import slow_product\n\ndef test_guard():\n    slow_product.block_test_invocation()\n"
        ),
    )
    hidden = descriptor(
        scenario,
        guard_id="fast-hidden-after-test-invocation-timeout",
        visibility=GuardVisibility.HIDDEN,
        source="def test_guard():\n    assert True\n",
    )
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    )

    # Keep the 30-second candidate hang distinct from Docker create/start
    # latency so the second partition tests continuation, not daemon speed.
    result = evaluate(
        environment,
        candidate,
        scenario,
        (visible, hidden),
        deadlines(invocation=10, phase=25),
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
    ).open_coding_task_environment(coding_task_request(candidate))

    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass
    with environment.finalization_phase(finalization_request()) as transport:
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


def test_harness_memory_mount_permissions_survive_into_finalization(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / ".agent-memory/state").mkdir(parents=True)
    (candidate / ".agent-memory/overlay").mkdir()
    writable_state = tmp_path / "run-state"
    readonly_overlay = tmp_path / "task-overlay"
    writable_state.mkdir()
    readonly_overlay.mkdir()
    (readonly_overlay / "index.txt").write_text("frozen\n", encoding="utf-8")
    bindings = (
        HarnessMemoryMountBinding(
            writable_state,
            PurePosixPath(".agent-memory/state"),
            True,
        ),
        HarnessMemoryMountBinding(
            readonly_overlay,
            PurePosixPath(".agent-memory/overlay"),
            False,
        ),
    )
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(coding_task_request(candidate, memory_mount_bindings=bindings))

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ) as transport:
            state_write = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "open('.agent-memory/state/agent.txt', 'w').write('agent')",
                    )
                )
            )
            overlay_write = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "open('.agent-memory/overlay/index.txt', 'w').write('changed')",
                    )
                )
            )

        with environment.finalization_phase(finalization_request()) as transport:
            finalization_write = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "open('.agent-memory/state/final.txt', 'w').write('final')",
                    )
                )
            )
            finalization_overlay_write = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "open('.agent-memory/overlay/index.txt', 'w').write('changed')",
                    )
                )
            )
    finally:
        environment.close()

    assert state_write.exit_code == 0
    assert finalization_write.exit_code == 0
    assert overlay_write.exit_code != 0
    assert finalization_overlay_write.exit_code != 0
    assert (writable_state / "agent.txt").read_text(encoding="utf-8") == "agent"
    assert (writable_state / "final.txt").read_text(encoding="utf-8") == "final"
    assert (readonly_overlay / "index.txt").read_text(encoding="utf-8") == "frozen\n"


def test_nested_agent_setup_binding_is_reserved_readonly_and_fully_cleaned(
    tmp_path: Path,
) -> None:
    scenario_root = tmp_path / "scenario"
    repository = scenario_root / "public/repository"
    repository.mkdir(parents=True)
    scenario = RepositoryScenario(
        schema_version=1,
        scenario_id="docker-agent-setup",
        version="1",
        source_revision="0123456789abcdef",
        bundle_root=scenario_root,
        repository_source_path=PurePosixPath("public/repository"),
        code_state_policy=CodeStatePolicy.RESET,
        coding_tasks=(
            CodingTask(
                coding_task_id="task-1",
                position=1,
                specification_path=PurePosixPath("public/coding_tasks/task.md"),
                specification="Read the installed skill.\n",
            ),
        ),
        authoritative_guards=(),
        evaluation_invocation_plan=EvaluationInvocationPlan((), frozenset()),
    )
    workspace_manager = WorkspaceManager(
        scenario=scenario,
        work_root=tmp_path / "workspace",
    )
    materialized = workspace_manager.materialize_coding_task(task_position=1)
    context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=workspace_manager,
        task_surface_root=tmp_path / "task-surfaces",
        memory_state_store=RunMemoryStateStore(
            tmp_path / "memory-state",
            benchmark_run_id="run-1",
        ),
        state_scopes=(),
        agent_setup_renderer=CodexAgentSetupRenderer(),
    )
    plan = MemorySetupPlan(
        mechanism_id="memory@v1",
        coding_task_id="task-1",
        contributions=(
            SkillBundle(
                contribution_id="memory-skills",
                owner="memory@v1",
                files=(
                    DeterministicFile(
                        PurePosixPath("remember/SKILL.md"),
                        b"# Remember\n",
                    ),
                ),
            ),
        ),
        state_scopes=(),
        required_agent_capabilities=frozenset({AgentCapability.SKILLS}),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )
    setup_manager = create_filesystem_memory_setup_manager()
    setup = setup_manager.materialize(
        plan,
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    (binding,) = context.resolved_workspace_bindings
    source_metadata = binding.source_path.lstat()
    source_seal = HarnessSourceFileSeal(
        device=source_metadata.st_dev,
        inode=source_metadata.st_ino,
        mode=stat.S_IMODE(source_metadata.st_mode),
        content_sha256=binding.content_sha256,
    )
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(
        coding_task_request(
            materialized.candidate_source,
            phase_deadline_policy=deadlines(environment=10),
            memory_mount_bindings=(
                HarnessMemoryMountBinding(
                    binding.source_path,
                    binding.workspace_relative_target,
                    False,
                    source_file_seal=source_seal,
                ),
            ),
        )
    )

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest(
                "attempt-1",
                AttemptPolicy(1, 5),
                deadlines(environment=10),
            )
        ) as transport:
            read = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "print(open('.agents/skills/remember/SKILL.md').read(), end='')",
                    )
                )
            )
            write = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "open('.agents/skills/remember/SKILL.md', 'w').write('changed')",
                    )
                )
            )
    finally:
        environment.close()

    placeholder = materialized.candidate_source / ".agents/skills/remember/SKILL.md"
    assert read.exit_code == 0
    assert read.stdout == "# Remember\n"
    assert write.exit_code != 0
    assert placeholder.read_bytes() == b""
    assert stat.S_IMODE(placeholder.stat().st_mode) == 0o444
    assert {
        str(path.relative_to(materialized.candidate_source))
        for path in (materialized.candidate_source / ".agents").rglob("*")
    } == {
        ".agents/skills",
        ".agents/skills/remember",
        ".agents/skills/remember/SKILL.md",
    }

    cleanup = setup_manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )
    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert not (materialized.candidate_source / ".agents").exists()
    assert not context.task_surface_root.exists()


def test_state_path_policy_enforces_nested_writes_in_a_real_container(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / ".agent-memory/state").mkdir(parents=True)
    store = RunMemoryStateStore(tmp_path / "run-state", benchmark_run_id="run-1")
    policy = MemoryStatePathPolicy(
        writable_files=(PurePosixPath("index.md"),),
        writable_directories=(PurePosixPath("_toolkit/metrics"),),
        package_managed_readonly_paths=(PurePosixPath("_toolkit/system.md"),),
    )
    scope = MemoryStateScope(
        "state",
        PurePosixPath("ai-wiki"),
        writable=True,
        path_policy=policy,
    )
    mount = MemoryStateMount(
        contribution_id="state-mount",
        owner="mechanism",
        state_scope_id=scope.scope_id,
        mount_path=PurePosixPath(".agent-memory/state"),
        initializer=DeterministicFileInitializer(
            (
                DeterministicFile(PurePosixPath("index.md"), b"index\n"),
                DeterministicFile(
                    PurePosixPath("_toolkit/system.md"),
                    b"managed\n",
                ),
            )
        ),
    )
    state_root = store.materialize_mount(scope, mount)
    seals = store.verify_package_managed_paths(scope, mount)
    binding = HarnessMemoryMountBinding(
        state_root,
        PurePosixPath(".agent-memory/state"),
        True,
        path_policy=policy,
        package_managed_seals=seals,
    )
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(coding_task_request(candidate, memory_mount_bindings=(binding,)))

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ) as transport:
            user_file_write = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "open('.agent-memory/state/index.md', 'w').write('updated')",
                    )
                )
            )
            generated_write = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "open('.agent-memory/state/_toolkit/metrics/event.json', 'w').write('{}')",
                    )
                )
            )
            package_write = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "open('.agent-memory/state/_toolkit/system.md', 'w').write('bad')",
                    )
                )
            )
            undeclared_write = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "open('.agent-memory/state/undeclared.md', 'w').write('bad')",
                    )
                )
            )
    finally:
        environment.close()

    assert user_file_write.exit_code == 0
    assert generated_write.exit_code == 0
    assert package_write.exit_code != 0
    assert undeclared_write.exit_code != 0
    assert (state_root / "index.md").read_text(encoding="utf-8") == "updated"
    assert (state_root / "_toolkit/metrics/event.json").read_text(encoding="utf-8") == "{}"
    assert (state_root / "_toolkit/system.md").read_text(encoding="utf-8") == "managed\n"
    assert not (state_root / "undeclared.md").exists()


def test_agent_can_read_but_cannot_modify_the_visible_guard_view(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    visible_guards = tmp_path / "visible-guards"
    visible_guards.mkdir()
    guard = visible_guards / "test_public.py"
    guard.write_text("public guard\n", encoding="utf-8")
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(
        coding_task_request(candidate, visible_guard_root=visible_guards)
    )

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ) as transport:
            read = transport.execute_agent_process(
                AgentProcessRequest(
                    ("python", "-c", "print(open('/visible-guards/test_public.py').read())")
                )
            )
            write = transport.execute_agent_process(
                AgentProcessRequest(
                    (
                        "python",
                        "-c",
                        "open('/visible-guards/test_public.py', 'w').write('changed')",
                    )
                )
            )
    finally:
        environment.close()

    assert read.exit_code == 0
    assert "public guard" in read.stdout
    assert write.exit_code != 0
    assert guard.read_text(encoding="utf-8") == "public guard\n"


def test_agent_phase_freezes_background_writers_before_snapshot(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    product = candidate / "product.py"
    product.write_text("answer = 42\n", encoding="utf-8")
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(
        coding_task_request(candidate, attempt_policy=AttemptPolicy(2, 5))
    )

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(2, 5), deadlines())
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
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-2", AttemptPolicy(2, 5), deadlines())
        ):
            time.sleep(1.2)
            assert product.read_text(encoding="utf-8") == "answer = 42\n"
    finally:
        environment.close()


def test_agent_deadline_is_one_monotonic_clock_across_transport_calls(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(
        coding_task_request(candidate, attempt_policy=AttemptPolicy(2, 1))
    )

    try:
        with (
            pytest.raises(AgentPhaseDeadlineExceeded),
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(2, 1), deadlines())
            ) as lease,
        ):
            first = lease.execute_agent_process(
                AgentProcessRequest(("python", "-c", "import time; time.sleep(.7)"))
            )
            assert first.exit_code == 0
            lease.execute_agent_process(
                AgentProcessRequest(("python", "-c", "import time; time.sleep(.7)"))
            )
        assert lease.evidence.grant_state is AttemptGrantState.REVOKED
        assert lease.evidence.environment_quiescent is True
    finally:
        environment.close()


def test_agent_deadline_watchdog_revokes_a_phase_that_never_uses_transport(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(
        coding_task_request(candidate, attempt_policy=AttemptPolicy(1, 1))
    )

    try:
        with (
            pytest.raises(AgentPhaseDeadlineExceeded),
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
            ) as lease,
        ):
            time.sleep(1.1)
            with pytest.raises(DockerExecutionError, match="revoking"):
                lease.execute_agent_process(AgentProcessRequest(("python", "-V")))

        assert lease.evidence.exit_reason is AgentPhaseExitReason.DEADLINE
        assert lease.evidence.grant_state is AttemptGrantState.REVOKED
        assert lease.evidence.environment_quiescent is True
    finally:
        environment.close()


def test_agent_phase_seals_revoked_grant_with_an_independent_close_clock(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    policy = deadlines()
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(
        coding_task_request(
            candidate,
            attempt_policy=AttemptPolicy(2, 5),
            phase_deadline_policy=policy,
        )
    )

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(2, 5), policy)
        ) as lease:
            assert lease.execute_agent_process(AgentProcessRequest(("python", "-V"))).exit_code == 0

        evidence = lease.evidence
        assert evidence.attempt_id == "attempt-1"
        assert evidence.grant_state is AttemptGrantState.REVOKED
        assert evidence.evidence_segment_sealed is True
        assert evidence.environment_quiescent is True
        assert evidence.exit_reason is AgentPhaseExitReason.NORMAL
        assert evidence.agent_deadline_monotonic == pytest.approx(
            evidence.agent_started_monotonic + 5
        )
        assert evidence.close_deadline_monotonic == pytest.approx(
            evidence.close_started_monotonic + policy.agent_phase_close_timeout_seconds
        )
        assert evidence.close_started_monotonic >= evidence.agent_ended_monotonic
        assert evidence.close_deadline_monotonic != evidence.agent_deadline_monotonic
    finally:
        environment.close()


class SyntheticParserError(RuntimeError):
    pass


@pytest.mark.parametrize("exit_path", ["parser_error", "transport_exception"])
def test_agent_phase_exception_paths_seal_before_a_new_grant(
    tmp_path: Path,
    exit_path: str,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    environment = DockerExecutionEnvironment(
        agent_image=PYTEST_IMAGE,
        evaluator_image=PYTEST_IMAGE,
        evaluator=PytestEvaluator(),
    ).open_coding_task_environment(
        coding_task_request(candidate, attempt_policy=AttemptPolicy(2, 5))
    )

    try:
        expected_error = (
            SyntheticParserError if exit_path == "parser_error" else DockerExecutionError
        )
        with (
            pytest.raises(expected_error),
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(2, 5), deadlines())
            ) as first_lease,
        ):
            if exit_path == "parser_error":
                raise SyntheticParserError("synthetic parser error")
            first_lease.begin_revoking()
            first_lease.execute_agent_process(AgentProcessRequest(("python", "-V")))

        assert first_lease.evidence.exit_reason is AgentPhaseExitReason.EXCEPTION
        assert first_lease.evidence.grant_state is AttemptGrantState.REVOKED
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-2", AttemptPolicy(2, 5), deadlines())
        ) as second_lease:
            pass
        assert second_lease.evidence.grant_id != first_lease.evidence.grant_id
    finally:
        environment.close()
