from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

FROZEN_AGENT_IMAGE = (
    "agent-memory-lab-runtime@sha256:"
    "a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9"
)


def _docker(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ("docker", *arguments),
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker is unavailable")
def test_frozen_agent_uses_shared_tmpfs_session_state_with_readonly_capture_candidate(
    tmp_path: Path,
) -> None:
    if _docker("image", "inspect", FROZEN_AGENT_IMAGE).returncode != 0:
        pytest.skip("the exact frozen Agent image is unavailable")

    candidate = tmp_path / "candidate"
    memory = tmp_path / "memory"
    memory_target = candidate / ".agent-memory"
    candidate.mkdir()
    memory.mkdir()
    memory_target.mkdir()
    source = candidate / "module.py"
    source.write_text("value = 1\n", encoding="utf-8")
    original_candidate = source.read_bytes()

    identity = uuid.uuid4().hex
    diagnostic = f"aml-learning-diagnostic-test-{identity}"
    capture = f"aml-learning-capture-test-{identity}"
    home_volume = f"aml-learning-home-tmpfs-test-{identity}"
    credential_volume = f"aml-learning-credential-tmpfs-test-{identity}"
    volumes = (home_volume, credential_volume)
    containers = (capture, diagnostic)
    volume_options = (
        (home_volume, "size=64m,mode=0700,uid=10001,gid=10001"),
        (credential_volume, "size=16m,mode=0711,uid=0,gid=0"),
    )
    for volume, options in volume_options:
        created = _docker(
            "volume",
            "create",
            "--driver",
            "local",
            "--opt",
            "type=tmpfs",
            "--opt",
            "device=tmpfs",
            "--opt",
            f"o={options}",
            volume,
        )
        assert created.returncode == 0

    common = (
        "--pull=never",
        "--network",
        "none",
        "--read-only",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        "--cap-add",
        "CHOWN",
        "--cap-add",
        "DAC_READ_SEARCH",
        "--cap-add",
        "KILL",
        "--cap-add",
        "SETGID",
        "--cap-add",
        "SETUID",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=16m",
        "--mount",
        f"type=volume,source={home_volume},dst=/home/agent",
        "--mount",
        f"type=volume,source={credential_volume},dst=/credential-store",
        "--mount",
        f"type=bind,src={memory},dst=/workspace/.agent-memory",
        "--env",
        "HOME=/home/agent",
    )
    try:
        created = _docker(
            "create",
            "--name",
            diagnostic,
            *common,
            "--mount",
            f"type=bind,src={candidate},dst=/workspace",
            FROZEN_AGENT_IMAGE,
            "python",
            "-c",
            "import time; time.sleep(300)",
        )
        assert created.returncode == 0
        assert _docker("start", diagnostic).returncode == 0
        prepared = _docker(
            "exec",
            "--user",
            "0:0",
            diagnostic,
            "python",
            "-c",
            (
                "from pathlib import Path; import os; "
                "root=Path('/credential-store/.claude'); root.mkdir(); "
                "root.chmod(0o700); os.chown(root,10001,10001)"
            ),
        )
        assert prepared.returncode == 0
        seeded = _docker(
            "exec",
            diagnostic,
            "python",
            "-c",
            (
                "from pathlib import Path; "
                "Path('/home/agent/session').write_text('home'); "
                "Path('/credential-store/.claude/session').write_text('credential'); "
                "Path('/workspace/module.py').write_text('diagnostic')"
            ),
        )
        assert seeded.returncode == 0
        assert _docker("pause", diagnostic).returncode == 0

        created = _docker(
            "create",
            "--name",
            capture,
            *common,
            "--mount",
            f"type=bind,src={candidate},dst=/workspace,readonly",
            FROZEN_AGENT_IMAGE,
            "python",
            "-c",
            "import time; time.sleep(300)",
        )
        assert created.returncode == 0
        assert _docker("start", capture).returncode == 0
        observed = _docker(
            "exec",
            capture,
            "python",
            "-c",
            (
                "from pathlib import Path; import json; denied=[]; "
                "exec(\"for p in [Path('/workspace/module.py'),"
                "Path('/workspace/new.py')]:\\n "
                "try: p.write_text('capture')\\n "
                "except OSError: denied.append(True)\"); "
                "Path('/workspace/.agent-memory/learned').write_text('memory'); "
                "print(json.dumps({"
                "'candidate_writes_denied':len(denied)==2,"
                "'home_state_shared':Path('/home/agent/session').read_text()=='home',"
                "'credential_state_shared':Path('/credential-store/.claude/session').read_text()"
                "=='credential','memory_write_succeeded':True},sort_keys=True))"
            ),
        )
        assert observed.returncode == 0
        assert json.loads(observed.stdout) == {
            "candidate_writes_denied": True,
            "credential_state_shared": True,
            "home_state_shared": True,
            "memory_write_succeeded": True,
        }
        assert source.read_bytes() == b"diagnostic"
        assert original_candidate != source.read_bytes()
    finally:
        for container in containers:
            _docker("rm", "-f", container)
        for volume in volumes:
            _docker("volume", "rm", "-f", volume)
