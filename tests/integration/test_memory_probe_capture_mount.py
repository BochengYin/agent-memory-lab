"""Provider-free validation of the exact capture-file bind used by memory probes."""

import json
import shutil
import subprocess
import uuid
from contextlib import nullcontext
from pathlib import Path

import pytest

from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    staged_codex_workspace_write_seccomp_security_opt,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import (
    CAPTURE_RELATIVE_PATH,
    CAPTURE_WORKSPACE_PATH,
    MemoryProbeCaptureMechanism,
    prepare_probe_sandbox_directories,
)
from agent_memory_lab.implementations.execution.docker import _DockerCodingTaskEnvironment
from agent_memory_lab.memory.state_store import RunMemoryStateStore
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.execution import HarnessMemoryMountBinding
from agent_memory_lab.models.memory import MemorySetupContext, MemoryStateView

FROZEN_AGENT_IMAGE = (
    "agent-memory-lab-runtime@sha256:"
    "a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9"
)


def _docker(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ("docker", *arguments), check=False, capture_output=True, text=True, timeout=30
    )


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker is unavailable")
@pytest.mark.parametrize("codex_sandbox", [False, True], ids=["outer-docker", "codex-sandbox"])
@pytest.mark.parametrize("protected_dirs", ["complete", "git-only"])
def test_readonly_capture_exposes_exact_writable_file_at_workspace_cwd(
    tmp_path: Path, codex_sandbox: bool, protected_dirs: str, codex_cli_version=None
) -> None:
    if _docker("image", "inspect", FROZEN_AGENT_IMAGE).returncode != 0:
        pytest.skip("the exact frozen Agent image is unavailable")
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "module.py").write_text("value = 1\n", encoding="utf-8")
    (candidate / CAPTURE_WORKSPACE_PATH.parent).mkdir()
    (candidate / ".git").mkdir()
    if protected_dirs == "complete":
        expected = (".codex", ".agents") + ((".aws",) if codex_cli_version == "0.159.1" else ())
        options = {"codex_cli_version": codex_cli_version} if codex_cli_version else {}
        assert prepare_probe_sandbox_directories(candidate, **options) == expected
    context = MemorySetupContext(
        benchmark_run_id="probe-bind-test", scenario_id="probe-scenario", coding_task_id="source",
        task_position=1, public_task_specification="Preserve public behavior.",
        agent_capabilities=frozenset({AgentCapability.DURABLE_STATE}),
        memory_state_view=MemoryStateView(scopes=()),
    )
    plan = MemoryProbeCaptureMechanism().build_coding_task_setup(context)
    scope, mount = plan.state_scopes[0], plan.contributions[0]
    store = RunMemoryStateStore(tmp_path / "state", benchmark_run_id="probe-bind-test")
    memory_root = store.materialize_mount(scope, mount)
    capture = memory_root / CAPTURE_RELATIVE_PATH
    initial_inode = capture.stat().st_ino
    binding = HarnessMemoryMountBinding(
        host_source=memory_root, relative_target=mount.mount_path, writable=scope.writable,
        mount_target=mount.mount_target, path_policy=scope.path_policy,
    )
    mounts = _DockerCodingTaskEnvironment._render_memory_mounts(binding)
    mount_arguments = tuple(argument for value in mounts for argument in ("--mount", value))
    program = """
import json, os
from pathlib import Path

relative = Path('memory-probe/capture.json')
absolute = Path('/workspace/memory-probe/capture.json')
relative.write_text('{"capture":"relative"}\\n')
relative_succeeded = absolute.read_text() == '{"capture":"relative"}\\n'
absolute.write_text('{"capture":"absolute"}\\n')
denied = {}
for name, path in {
    'candidate_edit': Path('/workspace/module.py'),
    'candidate_create': Path('/workspace/new.py'),
    'new_memory_file': Path('/workspace/memory-probe/extra.json'),
}.items():
    try:
        path.write_text('unexpected')
    except OSError as error:
        denied[name] = type(error).__name__
temporary = Path('/tmp/replacement.json')
temporary.write_text('replacement')
try:
    temporary.replace(absolute)
except OSError:
    denied['atomic_replace'] = 'denied'
print(json.dumps({
    'cwd': str(Path.cwd()), 'uid': os.getuid(),
    'relative_succeeded': relative_succeeded,
    'absolute_succeeded': relative.read_text() == '{"capture":"absolute"}\\n',
    'denied': sorted(denied),
}, sort_keys=True))
"""
    name = f"aml-probe-capture-file-{uuid.uuid4().hex}"
    try:
        seccomp = (
            staged_codex_workspace_write_seccomp_security_opt()
            if codex_sandbox else nullcontext(None)
        )
        command = (
            (
                "codex", "sandbox", "--config", 'sandbox_mode="workspace-write"',
                "--", "python", "-c", program,
            )
            if codex_sandbox else ("python", "-c", program)
        )
        with seccomp as security_opt:
            observed = _docker(
                "run", "--name", name, "--rm", "--pull=never", "--network", "none",
                "--read-only", "--user", "10001:10001", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--pids-limit", "128",
                "--memory", "256m", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
                "--tmpfs", "/home/agent:rw,nosuid,nodev,uid=10001,gid=10001,mode=0700,size=16m",
                "--env", "HOME=/home/agent", "--env", "CODEX_HOME=/home/agent",
                *(("--security-opt", security_opt) if security_opt else ()),
                "--mount", f"type=bind,src={candidate},dst=/workspace,readonly",
                *mount_arguments, "--workdir", "/workspace", FROZEN_AGENT_IMAGE, *command,
            )
        if codex_sandbox and protected_dirs == "git-only":
            assert observed.returncode != 0
            assert "bwrap: Can't mkdir /workspace/.agents:" in observed.stderr
            assert "Read-only file system" in observed.stderr
            assert capture.read_bytes() == b""
            assert (candidate / "module.py").read_text() == "value = 1\n"
            return
        assert observed.returncode == 0, observed.stderr
        assert json.loads(observed.stdout) == {
            "cwd": "/workspace", "uid": 10001,
            "relative_succeeded": True, "absolute_succeeded": True,
            "denied": ["atomic_replace", "candidate_create", "candidate_edit", "new_memory_file"],
        }
        assert capture.read_bytes() == b'{"capture":"absolute"}\n'
        assert capture.stat().st_ino == initial_inode
        assert (candidate / "module.py").read_text() == "value = 1\n"
        assert not (memory_root / "extra.json").exists()
    finally:
        _docker("rm", "-f", name)
