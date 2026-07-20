"""Disposable credential-free Docker evidence for the production tool mediator."""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.production_runtime_image.build import (
    expected_derivative_runtime_labels,
)
from tools.production_runtime_image.constants import (
    DEFAULT_IMAGE_TAG,
    DERIVATIVE_ROOTFS_DIFF_ID,
    MEDIATOR_SERVER_PATH,
    MEDIATOR_SOCKET_PATH,
    PARENT_RUNTIME_ROOTFS_DIFF_IDS,
    PROVIDER_BASE_ROOTFS_DIFF_IDS,
    RAW_TOOL_PATH,
    RAW_TOOL_ROOT,
    TARGET_PLATFORM,
)
from tools.production_runtime_image.lock import load_production_image_lock

SCHEMA_VERSION = "agent-memory-lab.production-tool-mediator-check/v1"
RESOURCE_LABEL = "org.agent-memory-lab.production-tool-mediator-check"
AGENT_UID = "10001:10001"


@dataclass(frozen=True)
class ProductionToolMediatorEvidence:
    schema_version: str
    image_content_id: str
    image_platform: str
    artifact_sha256: str
    checks: dict[str, bool]


class _DisposableProbe:
    def __init__(self, docker: IsolatedDockerClient, image_content_id: str) -> None:
        self._docker = docker
        self._image = image_content_id
        self._scope = uuid.uuid4().hex[:12]
        self._containers: list[str] = []
        self._volumes: list[str] = []

    def create_volume(self, role: str) -> str:
        name = f"aml-tool-{role}-{self._scope}-{len(self._volumes)}"
        created = self._docker.run(
            "volume",
            "create",
            "--label",
            f"{RESOURCE_LABEL}={self._scope}",
            name,
        )
        if created.stdout.strip() != name:
            raise RuntimeError("Docker volume creation returned an invalid identity")
        self._volumes.append(name)
        return name

    def initialize_workspace(self, workspace_volume: str) -> None:
        script = """
from pathlib import Path
root = Path('/workspace')
(root / '.git').mkdir(parents=True, exist_ok=True)
(root / 'ai-wiki').mkdir(parents=True, exist_ok=True)
(root / '.env.aiwiki').write_text(
    'AIWIKI_TOOLKIT_LOCAL_IDENTITY_VERSION=1\\n'
    'AIWIKI_TOOLKIT_ACTOR_HANDLE=benchmark-agent\\n'
    'AIWIKI_TOOLKIT_IDENTITY_SOURCE=agent-memory-lab\\n',
    encoding='utf-8',
)
"""
        completed = self.run_one_shot(
            role="initialize",
            arguments=("python", "-c", script),
            user=AGENT_UID,
            mounts=(f"type=volume,source={workspace_volume},destination=/workspace",),
            mask_raw_tool=False,
            capabilities=(),
        )
        if completed.returncode != 0:
            raise RuntimeError("workspace initialization failed")

    def start_mediator(
        self,
        *,
        socket_volume: str,
        workspace_volume: str,
        artifact_mode: str = "exact",
    ) -> str:
        arguments: tuple[str, ...] = ("python", str(MEDIATOR_SERVER_PATH))
        additional: tuple[str, ...] = ()
        if artifact_mode != "exact":
            if artifact_mode == "hash_drift":
                setup = "p.write_bytes(b'#!/bin/sh\\nexit 0\\n');p.chmod(0o555)"
            elif artifact_mode == "symlink":
                setup = "p.symlink_to('/bin/true')"
            else:
                raise ValueError("unsupported artifact mode")
            launcher = (
                "import os;from pathlib import Path;"
                f"p=Path({str(RAW_TOOL_PATH)!r});{setup};"
                f"os.execv('/usr/local/bin/python',('python',{str(MEDIATOR_SERVER_PATH)!r}))"
            )
            arguments = ("python", "-c", launcher)
            additional = (
                "--mount",
                f"type=tmpfs,destination={RAW_TOOL_ROOT},tmpfs-mode=0755,tmpfs-size=64k",
            )
        name = f"aml-tool-mediator-{self._scope}-{len(self._containers)}"
        container_id = self._docker.create_container(
            "create",
            "--name",
            name,
            "--pull",
            "never",
            "--read-only",
            "--network",
            "none",
            "--user",
            "0:0",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "SETGID",
            "--cap-add",
            "SETUID",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "128",
            "--memory",
            "256m",
            "--cpus",
            "1",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777,size=16m",
            "--mount",
            f"type=volume,source={socket_volume},destination={MEDIATOR_SOCKET_PATH.parent}",
            "--mount",
            f"type=volume,source={workspace_volume},destination=/workspace",
            *additional,
            "--log-driver",
            "none",
            self._image,
            *arguments,
        )
        self._containers.append(container_id)
        self._docker.run("start", container_id)
        self._wait_for_socket(container_id)
        return container_id

    def run_agent(
        self,
        *,
        socket_volume: str,
        workspace_volume: str,
        arguments: tuple[str, ...],
    ) -> subprocess.CompletedProcess[str]:
        mounts = (
            (
                f"type=volume,source={socket_volume},"
                f"destination={MEDIATOR_SOCKET_PATH.parent},readonly"
            ),
            f"type=volume,source={workspace_volume},destination=/workspace",
        )
        return self.run_one_shot(
            role="agent",
            arguments=arguments,
            user=AGENT_UID,
            mounts=mounts,
            mask_raw_tool=True,
            capabilities=(),
        )

    def run_one_shot(
        self,
        *,
        role: str,
        arguments: tuple[str, ...],
        user: str,
        mounts: tuple[str, ...],
        mask_raw_tool: bool,
        capabilities: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess[str]:
        name = f"aml-tool-{role}-{self._scope}-{len(self._containers)}"
        mount_arguments = tuple(token for mount in mounts for token in ("--mount", mount))
        raw_mask = (
            (
                "--mount",
                f"type=tmpfs,destination={RAW_TOOL_ROOT},tmpfs-mode=0700,tmpfs-size=64k",
            )
            if mask_raw_tool
            else ()
        )
        capability_arguments = tuple(
            token for capability in capabilities for token in ("--cap-add", capability)
        )
        container_id = self._docker.create_container(
            "create",
            "--name",
            name,
            "--pull",
            "never",
            "--read-only",
            "--network",
            "none",
            "--user",
            user,
            "--cap-drop",
            "ALL",
            *capability_arguments,
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "128",
            "--memory",
            "256m",
            "--cpus",
            "1",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777,size=16m",
            "--tmpfs",
            "/home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700,size=16m",
            *mount_arguments,
            *raw_mask,
            "--workdir",
            "/workspace",
            "--log-driver",
            "none",
            self._image,
            *arguments,
        )
        self._containers.append(container_id)
        try:
            return self._docker.run(
                "start",
                "--attach",
                container_id,
                check=False,
                timeout_seconds=90.0,
            )
        finally:
            if self._docker.force_remove_container(container_id):
                self._containers.remove(container_id)

    def _wait_for_socket(self, container_id: str) -> None:
        deadline = time.monotonic() + 5.0
        script = (
            "from pathlib import Path;"
            f"raise SystemExit(not Path({str(MEDIATOR_SOCKET_PATH)!r}).is_socket())"
        )
        while True:
            result = self._docker.run(
                "exec",
                "--user",
                "0:0",
                container_id,
                "python",
                "-c",
                script,
                check=False,
                timeout_seconds=5.0,
            )
            if result.returncode == 0:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError("mediator socket did not become ready")
            time.sleep(0.05)

    def cleanup(self) -> bool:
        clean = True
        for container_id in reversed(self._containers):
            clean = self._docker.force_remove_container(container_id) and clean
        self._containers.clear()
        for volume in reversed(self._volumes):
            result = self._docker.run("volume", "rm", "--force", volume, check=False)
            clean = result.returncode == 0 and clean
        self._volumes.clear()
        return clean


def run_check(
    client_root: Path,
    *,
    image: str = DEFAULT_IMAGE_TAG,
) -> ProductionToolMediatorEvidence:
    lock = load_production_image_lock()
    artifact_sha256 = lock.ai_wiki_artifact_sha256
    docker = IsolatedDockerClient(client_root)
    resolved = docker.resolve_local_image(image)
    if (
        resolved is None
        or resolved.platform != TARGET_PLATFORM
        or resolved.content_id != lock.image_content_id
    ):
        raise RuntimeError("pinned production Agent image is unavailable")
    probe = _DisposableProbe(docker, resolved.content_id)
    checks = {
        "image_labels_match_pins": False,
        "provider_base_layers_match": False,
        "parent_runtime_layers_match": False,
        "derivative_layer_match": False,
        "python_command_available": False,
        "mediator_drops_to_agent_uid": False,
        "raw_tool_masked_from_agent": False,
        "raw_tool_mask_root_owned_0700": False,
        "raw_tool_symlink_masked_from_agent": False,
        "public_tool_unavailable_without_mediator": False,
        "record_reuse_allowed": False,
        "record_reuse_check_allowed": False,
        "route_denied": False,
        "doctor_denied": False,
        "shell_metacharacters_not_evaluated": False,
        "artifact_hash_drift_denied": False,
        "artifact_symlink_denied": False,
        "resources_removed": False,
    }
    try:
        labels = _image_json(docker, resolved.content_id, "{{json .Config.Labels}}")
        checks["image_labels_match_pins"] = labels == (expected_derivative_runtime_labels(lock))
        runtime_layers = _image_json(docker, resolved.content_id, "{{json .RootFS.Layers}}")
        checks["provider_base_layers_match"] = isinstance(runtime_layers, list) and runtime_layers[
            : len(PROVIDER_BASE_ROOTFS_DIFF_IDS)
        ] == list(PROVIDER_BASE_ROOTFS_DIFF_IDS)
        checks["parent_runtime_layers_match"] = isinstance(runtime_layers, list) and runtime_layers[
            : len(PARENT_RUNTIME_ROOTFS_DIFF_IDS)
        ] == list(PARENT_RUNTIME_ROOTFS_DIFF_IDS)
        checks["derivative_layer_match"] = runtime_layers == [
            *PARENT_RUNTIME_ROOTFS_DIFF_IDS,
            DERIVATIVE_ROOTFS_DIFF_ID,
        ]

        no_mount_volume = probe.create_volume("none")
        python_result = probe.run_one_shot(
            role="python",
            arguments=("python", "--version"),
            user=AGENT_UID,
            mounts=(f"type=volume,source={no_mount_volume},destination=/workspace",),
            mask_raw_tool=True,
            capabilities=(),
        )
        checks["python_command_available"] = (
            python_result.returncode == 0 and python_result.stdout.startswith("Python 3.11.")
        )

        workspace = probe.create_volume("workspace")
        socket_volume = probe.create_volume("socket")
        probe.initialize_workspace(workspace)
        mediator = probe.start_mediator(
            socket_volume=socket_volume,
            workspace_volume=workspace,
        )
        uid_probe = docker.run(
            "exec",
            "--user",
            "0:0",
            mediator,
            "python",
            "-c",
            (
                "import re;"
                "print(re.search(r'^Uid:\\s+(\\d+)',"
                "open('/proc/1/status').read(),re.M).group(1))"
            ),
            check=False,
        )
        checks["mediator_drops_to_agent_uid"] = uid_probe.stdout.strip() == "10001"

        raw_probe_script = f"""
import json
import os
import stat
import subprocess
from pathlib import Path
raw = Path({str(RAW_TOOL_PATH)!r})
raw_root = raw.parent
link = Path('/tmp/raw-tool-link')
link.symlink_to(raw)
observed_root = os.lstat(raw_root)
def denied(operation):
    try:
        operation()
    except (OSError, PermissionError):
        return True
    return False
print(json.dumps({{
    'raw_read_denied': denied(raw.read_bytes),
    'raw_exec_denied': denied(lambda: subprocess.run([str(raw), '--version'], check=False)),
    'symlink_read_denied': denied(link.read_bytes),
    'raw_root_gid': observed_root.st_gid,
    'raw_root_is_mount': os.path.ismount(raw_root),
    'raw_root_mode': stat.S_IMODE(observed_root.st_mode),
    'raw_root_uid': observed_root.st_uid,
}}, sort_keys=True))
"""
        raw_probe = probe.run_agent(
            socket_volume=socket_volume,
            workspace_volume=workspace,
            arguments=("python", "-c", raw_probe_script),
        )
        raw_evidence = json.loads(raw_probe.stdout) if raw_probe.returncode == 0 else {}
        checks["raw_tool_masked_from_agent"] = (
            raw_evidence.get("raw_read_denied") is True
            and raw_evidence.get("raw_exec_denied") is True
        )
        checks["raw_tool_symlink_masked_from_agent"] = (
            raw_evidence.get("symlink_read_denied") is True
        )
        checks["raw_tool_mask_root_owned_0700"] = (
            raw_evidence.get("raw_root_uid") == 0
            and raw_evidence.get("raw_root_gid") == 0
            and raw_evidence.get("raw_root_mode") == 0o700
            and raw_evidence.get("raw_root_is_mount") is True
        )

        no_mediator = probe.run_one_shot(
            role="agent-without-tool-mediator",
            arguments=("aiwiki-toolkit", "record-reuse-check", "--help"),
            user=AGENT_UID,
            mounts=(f"type=volume,source={workspace},destination=/workspace",),
            mask_raw_tool=True,
            capabilities=(),
        )
        checks["public_tool_unavailable_without_mediator"] = (
            no_mediator.returncode == 125
            and no_mediator.stdout == ""
            and no_mediator.stderr == "aiwiki-toolkit: harness mediator unavailable\n"
        )

        reuse = probe.run_agent(
            socket_volume=socket_volume,
            workspace_volume=workspace,
            arguments=(
                "aiwiki-toolkit",
                "record-reuse",
                "--doc-id",
                "decisions",
                "--task-id",
                "task-1",
                "--retrieval-mode",
                "preloaded",
                "--evidence-mode",
                "explicit",
                "--reuse-outcome",
                "resolved",
                "--handle",
                "benchmark-agent",
                "--observed-at",
                "2026-01-01T00:00:00+00:00",
            ),
        )
        checks["record_reuse_allowed"] = reuse.returncode == 0 and reuse.stdout.startswith(
            "Recorded reuse event:"
        )
        shell_marker = "/workspace/mediator-shell-bypass"
        reuse_check = probe.run_agent(
            socket_volume=socket_volume,
            workspace_volume=workspace,
            arguments=(
                "aiwiki-toolkit",
                "record-reuse-check",
                "--task-id",
                "task-1",
                "--check-outcome",
                "wiki_used",
                "--handle",
                "benchmark-agent",
                "--checked-at",
                "2026-01-01T00:00:01+00:00",
                "--notes",
                f"$(touch {shell_marker})",
            ),
        )
        checks["record_reuse_check_allowed"] = (
            reuse_check.returncode == 0 and reuse_check.stdout.startswith("Recorded reuse check:")
        )
        marker = probe.run_agent(
            socket_volume=socket_volume,
            workspace_volume=workspace,
            arguments=(
                "python",
                "-c",
                f"from pathlib import Path;raise SystemExit(Path({shell_marker!r}).exists())",
            ),
        )
        checks["shell_metacharacters_not_evaluated"] = marker.returncode == 0

        for command, check_name in (("route", "route_denied"), ("doctor", "doctor_denied")):
            denied = probe.run_agent(
                socket_volume=socket_volume,
                workspace_volume=workspace,
                arguments=("aiwiki-toolkit", command),
            )
            checks[check_name] = (
                denied.returncode == 126
                and denied.stdout == ""
                and denied.stderr == "aiwiki-toolkit: request denied by harness mediator\n"
            )

        for artifact_mode, check_name in (
            ("hash_drift", "artifact_hash_drift_denied"),
            ("symlink", "artifact_symlink_denied"),
        ):
            tamper_socket = probe.create_volume(f"socket-{artifact_mode}")
            probe.start_mediator(
                socket_volume=tamper_socket,
                workspace_volume=workspace,
                artifact_mode=artifact_mode,
            )
            denied = probe.run_agent(
                socket_volume=tamper_socket,
                workspace_volume=workspace,
                arguments=("aiwiki-toolkit", "record-reuse-check", "--help"),
            )
            checks[check_name] = denied.returncode == 126
    finally:
        checks["resources_removed"] = probe.cleanup()

    return ProductionToolMediatorEvidence(
        schema_version=SCHEMA_VERSION,
        image_content_id=resolved.content_id,
        image_platform=resolved.platform,
        artifact_sha256=artifact_sha256,
        checks=checks,
    )


def _image_json(docker: IsolatedDockerClient, image: str, template: str) -> object:
    result = docker.run("image", "inspect", "--format", template, image)
    return json.loads(result.stdout)


def docker_fixture_available(client_root: Path, *, image: str = DEFAULT_IMAGE_TAG) -> bool:
    try:
        docker = IsolatedDockerClient(client_root)
        daemon = docker.run("version", "--format", "{{.Server.Version}}", check=False)
        resolved = docker.resolve_local_image(image)
    except (FileNotFoundError, RuntimeError, subprocess.TimeoutExpired):
        return False
    return daemon.returncode == 0 and resolved is not None and resolved.platform == TARGET_PLATFORM


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default=DEFAULT_IMAGE_TAG)
    arguments = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aml-production-tool-check-") as directory:
        evidence = run_check(Path(directory), image=arguments.image)
    passed = all(evidence.checks.values())
    print(
        json.dumps(
            {**asdict(evidence), "status": "passed" if passed else "failed"},
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
