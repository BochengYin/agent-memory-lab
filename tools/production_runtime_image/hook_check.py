"""Disposable credential-free Docker evidence for the production hook sidecar."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import subprocess
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from agent_memory_lab.execution.hook_dispatch_evidence import (
    parse_sanitized_hook_dispatch_evidence,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)
from tools.production_runtime_image.constants import DEFAULT_IMAGE_TAG, TARGET_PLATFORM
from tools.production_runtime_image.lock import load_production_image_lock

SCHEMA_VERSION = "agent-memory-lab.production-hook-sidecar-check/v1"
RESOURCE_LABEL = "org.agent-memory-lab.production-hook-sidecar-check"
AGENT_UID = "10001:10001"
CODING_TASK_ID = "production-hook-check-task"
HANDLER_CONTENT = b"""#!/usr/bin/python3
import json
import sys

payload = json.load(sys.stdin)
print(json.dumps(
    {"additionalContext": "admitted", "event": payload["hook_event_name"]},
    sort_keys=True,
))
"""


@dataclass(frozen=True)
class ProductionHookSidecarEvidence:
    schema_version: str
    image_content_id: str
    image_platform: str
    handler_content_sha256: str
    checks: dict[str, bool]


def build_hook_check_manifest(
    *,
    source_path: str,
    handler_content_sha256: str,
) -> dict[str, object]:
    return {
        "coding_task_id": CODING_TASK_ID,
        "handlers": [
            {
                "allowed_exit_codes": [0],
                "contribution_id": "self-improvement-loop-hooks",
                "dispatch_policy": {
                    "cadence_effect_evidence": {
                        "content_sha256": "9" * 64,
                        "evidence_id": "production-hook-check-cadence",
                        "native_hook_contract_version": "codex-notify-v1",
                        "provider_id": "codex",
                    },
                    "deduplication_policy": ("same_dispatch_id_transport_retry_only"),
                    "effect_policy": "context_only_read_only",
                    "identity_source": "harness_dispatch_id",
                    "native_hook_contract_version": "codex-notify-v1",
                    "provider_exactly_once_claimed": False,
                    "provider_id": "codex",
                },
                "effect_policy": "context_only_read_only",
                "handler_content_sha256": handler_content_sha256,
                "hook_id": "context",
                "input_limit_bytes": 64 * 1024,
                "native_event": "SessionStart",
                "output_limit_bytes": 64 * 1024,
                "private_handler_path": ("/run/agent-memory-lab/hook-dispatch/handlers/0"),
                "provider_id": "codex",
                "source_path": source_path,
                "termination_timeout_seconds": 1.0,
                "timeout_seconds": 5.0,
            }
        ],
        "schema_version": 1,
    }


class _DisposableHookProbe:
    def __init__(self, docker: IsolatedDockerClient, image_content_id: str) -> None:
        self._docker = docker
        self._image = image_content_id
        self._scope = uuid.uuid4().hex[:12]
        self._containers: list[str] = []
        self._volumes: list[str] = []

    def create_volume(self, role: str) -> str:
        name = f"aml-hook-{role}-{self._scope}-{len(self._volumes)}"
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

    def start_sidecar(
        self,
        *,
        socket_volume: str,
        workspace_volume: str,
        handler_source: Path,
        manifest: dict[str, object],
    ) -> str:
        encoded_manifest = base64.b64encode(
            json.dumps(
                manifest,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).decode("ascii")
        name = f"aml-hook-sidecar-{self._scope}"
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
            "--group-add",
            "10001",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "128",
            "--memory",
            "256m",
            "--cpus",
            "1",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=16m",
            "--tmpfs",
            "/run/agent-memory-lab/hook-dispatch:rw,exec,nosuid,nodev,mode=0700,size=8m",
            "--mount",
            f"type=volume,source={socket_volume},destination=/run/agent-memory-lab",
            "--mount",
            f"type=volume,source={workspace_volume},destination=/workspace,readonly",
            "--mount",
            (f"type=bind,src={handler_source},dst=/opt/agent-memory-lab/hook-input/0,readonly"),
            "--workdir",
            "/workspace",
            "--env",
            f"AGENT_MEMORY_LAB_HOOK_MANIFEST_B64={encoded_manifest}",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--log-driver",
            "none",
            self._image,
            "python",
            "/opt/agent-memory-lab/runtime/hook_dispatch_mediator_server.py",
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
        transport_dispatch_id: str | None,
    ) -> dict[str, object]:
        dispatch_id_literal = repr(transport_dispatch_id)
        script = r"""
import json
import os
import stat
import subprocess
from pathlib import Path

payload = b'{"hook_event_name":"SessionStart","session_id":"session-1"}\n'
command = [
    "/opt/agent-memory-lab/bin/hook-dispatch-relay",
    "--provider-id", "codex",
    "--contribution-id", "self-improvement-loop-hooks",
    "--hook-id", "context",
]
environment = dict(os.environ)
transport_dispatch_id = __TRANSPORT_DISPATCH_ID__
if transport_dispatch_id is not None:
    environment["AGENT_MEMORY_LAB_HOOK_DISPATCH_ID"] = transport_dispatch_id
result = subprocess.run(
    command,
    input=payload,
    capture_output=True,
    env=environment,
    check=False,
)
socket_metadata = Path("/run/agent-memory-lab/hook-dispatch.sock").stat()
print(json.dumps({
    "private_handler_absent": not Path("/run/agent-memory-lab/hook-dispatch/handlers/0").exists(),
    "source_handler_absent": not Path("/opt/agent-memory-lab/hook-input/0").exists(),
    "socket_is_socket": stat.S_ISSOCK(socket_metadata.st_mode),
    "returncode": result.returncode,
    "stderr": result.stderr.decode("utf-8"),
    "stdout": result.stdout.decode("utf-8"),
}, sort_keys=True))
""".replace("__TRANSPORT_DISPATCH_ID__", dispatch_id_literal)
        completed = self._run_one_shot(
            role="agent",
            arguments=("python", "-c", script),
            user=AGENT_UID,
            mounts=(
                (f"type=volume,source={socket_volume},destination=/run/agent-memory-lab,readonly"),
                f"type=volume,source={workspace_volume},destination=/workspace",
            ),
        )
        if completed.returncode != 0:
            raise RuntimeError("Agent hook dispatch probe failed: " + completed.stderr.strip())
        value = json.loads(completed.stdout)
        if not isinstance(value, dict):
            raise RuntimeError("Agent hook dispatch probe returned an invalid report")
        return value

    def inspect_private_state(self, sidecar_id: str) -> dict[str, object]:
        script = r"""
import json
import os
import stat
from pathlib import Path

def metadata(path):
    value = path.stat()
    return {"gid": value.st_gid, "mode": stat.S_IMODE(value.st_mode), "uid": value.st_uid}

print(json.dumps({
    "descriptor": metadata(Path("/run/agent-memory-lab/hook-dispatch/descriptor.json")),
    "handler": metadata(Path("/run/agent-memory-lab/hook-dispatch/handlers/0")),
    "ledger": metadata(Path("/run/agent-memory-lab/hook-dispatch/dispatch.jsonl")),
    "network_mode": Path("/proc/1/net/route").read_text(encoding="utf-8"),
    "private_root": metadata(Path("/run/agent-memory-lab/hook-dispatch")),
    "socket": metadata(Path("/run/agent-memory-lab/hook-dispatch.sock")),
}, sort_keys=True))
"""
        completed = self._docker.run(
            "exec",
            "--user",
            "0:0",
            sidecar_id,
            "python",
            "-c",
            script,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError("hook private-state probe failed: " + completed.stderr.strip())
        value = json.loads(completed.stdout)
        if not isinstance(value, dict):
            raise RuntimeError("hook private-state probe returned an invalid report")
        return value

    def export_evidence(self, sidecar_id: str) -> bytes:
        completed = self._docker.run(
            "exec",
            "--user",
            "0:0",
            sidecar_id,
            "python",
            "/opt/agent-memory-lab/runtime/hook_dispatch_mediator_server.py",
            "--export-evidence",
        )
        return completed.stdout.encode("utf-8")

    def _run_one_shot(
        self,
        *,
        role: str,
        arguments: tuple[str, ...],
        user: str,
        mounts: tuple[str, ...],
    ) -> subprocess.CompletedProcess[str]:
        name = f"aml-hook-{role}-{self._scope}-{len(self._containers)}"
        mount_arguments = tuple(token for mount in mounts for token in ("--mount", mount))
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
            "--workdir",
            "/workspace",
            "--env",
            "HOME=/home/agent",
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
                timeout_seconds=30.0,
            )
        finally:
            if self._docker.force_remove_container(container_id):
                self._containers.remove(container_id)

    def _wait_for_socket(self, sidecar_id: str) -> None:
        deadline = time.monotonic() + 5.0
        script = (
            "from pathlib import Path;"
            "raise SystemExit(not Path('/run/agent-memory-lab/hook-dispatch.sock').is_socket())"
        )
        while True:
            observed = self._docker.run(
                "exec",
                "--user",
                "0:0",
                sidecar_id,
                "python",
                "-c",
                script,
                check=False,
                timeout_seconds=5.0,
            )
            if observed.returncode == 0:
                return
            if time.monotonic() >= deadline:
                status = self._docker.run(
                    "inspect",
                    "--format",
                    "{{.State.Status}}",
                    sidecar_id,
                    check=False,
                )
                observed_status = status.stdout.strip() if status.returncode == 0 else "unavailable"
                raise RuntimeError(
                    "hook dispatch socket did not become ready; container status: "
                    + observed_status
                )
            time.sleep(0.05)

    def cleanup(self) -> bool:
        clean = True
        for container_id in reversed(self._containers):
            clean = self._docker.force_remove_container(container_id) and clean
        self._containers.clear()
        for volume in reversed(self._volumes):
            removed = self._docker.run("volume", "rm", "--force", volume, check=False)
            clean = removed.returncode == 0 and clean
        self._volumes.clear()
        return clean


def run_check(
    client_root: Path,
    *,
    image: str = DEFAULT_IMAGE_TAG,
) -> ProductionHookSidecarEvidence:
    lock = load_production_image_lock()
    docker = IsolatedDockerClient(client_root / "docker-client")
    resolved = docker.resolve_local_image(image)
    if (
        resolved is None
        or resolved.platform != TARGET_PLATFORM
        or resolved.content_id != lock.image_content_id
    ):
        raise RuntimeError("pinned production Agent image is unavailable")
    handler = client_root / "handler.py"
    handler.write_bytes(HANDLER_CONTENT)
    handler.chmod(0o555)
    handler_sha256 = hashlib.sha256(HANDLER_CONTENT).hexdigest()
    source_path = "/opt/agent-memory-lab/hook-input/0"
    manifest = build_hook_check_manifest(
        source_path=source_path,
        handler_content_sha256=handler_sha256,
    )
    probe = _DisposableHookProbe(docker, resolved.content_id)
    checks = {
        "agent_cannot_see_handler_source": False,
        "agent_cannot_see_private_handler": False,
        "dispatch_completed": False,
        "handler_is_root_private": False,
        "ledger_and_descriptor_are_root_private": False,
        "network_is_none": False,
        "sanitized_export_is_strict_and_contiguous": False,
        "socket_is_agent_group_only": False,
        "transport_retry_is_deduplicated": False,
        "resources_removed": False,
    }
    try:
        socket_volume = probe.create_volume("sockets")
        workspace_volume = probe.create_volume("workspace")
        sidecar = probe.start_sidecar(
            socket_volume=socket_volume,
            workspace_volume=workspace_volume,
            handler_source=handler,
            manifest=manifest,
        )
        first_agent_report = probe.run_agent(
            socket_volume=socket_volume,
            workspace_volume=workspace_volume,
            transport_dispatch_id=None,
        )
        checks["agent_cannot_see_handler_source"] = (
            first_agent_report.get("source_handler_absent") is True
        )
        checks["agent_cannot_see_private_handler"] = (
            first_agent_report.get("private_handler_absent") is True
        )
        if first_agent_report.get("returncode") != 0:
            raise RuntimeError(
                "hook relay invocation failed: " + json.dumps(first_agent_report, sort_keys=True)
            )
        expected_output = '{"additionalContext": "admitted", "event": "SessionStart"}\n'
        first_sanitized = parse_sanitized_hook_dispatch_evidence(
            probe.export_evidence(sidecar),
            expected_coding_task_id=CODING_TASK_ID,
        )
        if first_sanitized.dispatch_count != 1:
            raise RuntimeError("first hook dispatch did not produce one sealed entry")
        second_agent_report = probe.run_agent(
            socket_volume=socket_volume,
            workspace_volume=workspace_volume,
            transport_dispatch_id=first_sanitized.dispatches[0].hook_dispatch_id,
        )
        checks["dispatch_completed"] = (
            first_agent_report.get("stdout") == expected_output
            and first_agent_report.get("stderr") == ""
            and first_agent_report.get("socket_is_socket") is True
            and second_agent_report.get("returncode") == 0
            and second_agent_report.get("stdout") == expected_output
            and second_agent_report.get("stderr") == ""
        )
        private = probe.inspect_private_state(sidecar)
        checks["handler_is_root_private"] = private.get("handler") == {
            "gid": 0,
            "mode": 0o500,
            "uid": 0,
        }
        checks["ledger_and_descriptor_are_root_private"] = all(
            private.get(name) == {"gid": 0, "mode": 0o600, "uid": 0}
            for name in ("ledger", "descriptor")
        )
        checks["socket_is_agent_group_only"] = private.get("socket") == {
            "gid": 10001,
            "mode": 0o660,
            "uid": 0,
        }
        checks["network_is_none"] = private.get("network_mode") == (
            "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask"
            "\t\tMTU\tWindow\tIRTT                                                       \n"
        )
        sanitized = parse_sanitized_hook_dispatch_evidence(
            probe.export_evidence(sidecar),
            expected_coding_task_id=CODING_TASK_ID,
        )
        checks["sanitized_export_is_strict_and_contiguous"] = (
            sanitized.dispatch_count == 1
            and sanitized.completed_dispatch_count == 1
            and sanitized.failed_dispatch_count == 0
            and sanitized.dispatches[0].provider_payload_key_set
            == ("hook_event_name", "session_id")
        )
        checks["transport_retry_is_deduplicated"] = (
            sanitized.unique_hook_dispatch_id_count == 1
            and sanitized.dispatches[0].dispatch_sequence == 1
        )
    finally:
        checks["resources_removed"] = probe.cleanup()
    return ProductionHookSidecarEvidence(
        schema_version=SCHEMA_VERSION,
        image_content_id=resolved.content_id,
        image_platform=resolved.platform,
        handler_content_sha256=handler_sha256,
        checks=checks,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default=DEFAULT_IMAGE_TAG)
    arguments = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="aml-production-hook-check-") as directory:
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
