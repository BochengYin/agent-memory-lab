"""Credential-free proof of the OAuth Agent container capability boundary."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
    CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    _PREPARE_STORE_SCRIPT,
    OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    IsolatedDockerClient,
)
from tools.production_runtime_image.constants import (
    DEFAULT_IMAGE_TAG,
    TARGET_PLATFORM,
)

_CONTAINER_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z")
_IMAGE_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_OWNERSHIP_LABEL = "agent-memory-lab.feasibility-oauth-capability-proof"
_SCHEMA_VERSION = "agent-memory-lab.oauth-container-capability-proof/v2"
_FROZEN_ROOT_CAPABILITIES = (
    "CHOWN",
    "DAC_READ_SEARCH",
    "KILL",
    "SETGID",
    "SETUID",
)
_FROZEN_INSPECTED_ROOT_CAPABILITIES = tuple(
    f"CAP_{capability}" for capability in _FROZEN_ROOT_CAPABILITIES
)
_INSPECTED_NO_NEW_PRIVILEGES_OPTIONS = frozenset({"no-new-privileges", "no-new-privileges:true"})
_FROZEN_ROOT_CAPABILITY_MASK = 0xE5
_MAXIMUM_STATUS_CAPTURE_BYTES = 4096

_AGENT_WAIT_SCRIPT = """
import time

time.sleep(120)
""".strip()

_ROOT_AND_AGENT_STATUS_SCRIPT = r"""
import json
import sys

if len(sys.argv) != 2:
    raise RuntimeError
prepare_store_script = sys.argv[1]

def status(path):
    fields = {}
    with open(path, 'r', encoding='ascii') as source:
        for line in source:
            name, separator, value = line.partition(':')
            if separator:
                fields[name] = value.strip()
    uid_values = tuple(int(value) for value in fields['Uid'].split())
    gid_values = tuple(int(value) for value in fields['Gid'].split())
    if len(uid_values) != 4 or len(set(uid_values)) != 1:
        raise RuntimeError
    if len(gid_values) != 4 or len(set(gid_values)) != 1:
        raise RuntimeError
    return {
        'uid': uid_values[0],
        'gid': gid_values[0],
        'permitted': int(fields['CapPrm'], 16),
        'effective': int(fields['CapEff'], 16),
        'bounding': int(fields['CapBnd'], 16),
    }

agent = status('/proc/1/status')
root = status('/proc/self/status')
agent.pop('bounding')
sys.argv = [
    'agent-memory-lab-oauth-prepare-store',
    '/credential-store',
    '/credential-store/.claude',
]
exec(compile(prepare_store_script, '<oauth-prepare-store>', 'exec'))
print(json.dumps({'agent': agent, 'root': root}, sort_keys=True, separators=(',', ':')))
""".strip()

_PROVIDER_ROLE_STATUS_SCRIPT = r"""
import json

fields = {}
with open('/proc/self/status', 'r', encoding='ascii') as source:
    for line in source:
        name, separator, value = line.partition(':')
        if separator:
            fields[name] = value.strip()
uid_values = tuple(int(value) for value in fields['Uid'].split())
gid_values = tuple(int(value) for value in fields['Gid'].split())
if len(uid_values) != 4 or len(set(uid_values)) != 1:
    raise RuntimeError
if len(gid_values) != 4 or len(set(gid_values)) != 1:
    raise RuntimeError
print(json.dumps({
    'uid': uid_values[0],
    'gid': gid_values[0],
    'permitted': int(fields['CapPrm'], 16),
    'effective': int(fields['CapEff'], 16),
}, sort_keys=True, separators=(',', ':')))
""".strip()


class OAuthContainerCapabilityProofFailed(RuntimeError):
    """The secret-free runtime capability proof could not be established."""


@dataclass(frozen=True)
class OAuthContainerCapabilityEvidence:
    """Fixed, secret-free evidence emitted only after every invariant passes."""

    def to_payload(self) -> dict[str, object]:
        return {
            "agent_effective_capabilities_empty": True,
            "agent_permitted_capabilities_empty": True,
            "agent_uid": 10001,
            "container_removed": True,
            "host_config_cap_add_exact": True,
            "host_config_cap_drop_all": True,
            "host_config_no_bind_mounts": True,
            "host_config_no_new_privileges": True,
            "host_config_non_privileged": True,
            "host_config_readonly_rootfs": True,
            "inspect_runtime_no_bind_mounts": True,
            "network_disabled": True,
            "prepare_store_completed": True,
            "provider_effective_capabilities_empty": True,
            "provider_permitted_capabilities_empty": True,
            "provider_uid": 10001,
            "root_bounding_capabilities_exact": True,
            "root_effective_capabilities_exact": True,
            "root_permitted_capabilities_exact": True,
            "root_capabilities": list(_FROZEN_ROOT_CAPABILITIES),
            "root_uid": 0,
            "schema_version": _SCHEMA_VERSION,
            "status": "PASS",
        }


def build_capability_proof_container_arguments(
    *,
    container_name: str,
    image_content_id: str,
) -> tuple[str, ...]:
    """Build the disposable no-network container used by the live proof."""

    if type(container_name) is not str or _CONTAINER_NAME.fullmatch(container_name) is None:
        raise ValueError("container_name must be a safe Docker container name")
    if type(image_content_id) is not str or _IMAGE_CONTENT_ID.fullmatch(image_content_id) is None:
        raise ValueError("image_content_id must be a SHA-256 content id")
    capability_arguments = tuple(
        argument
        for capability in OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES
        for argument in ("--cap-add", capability)
    )
    return (
        "create",
        "--name",
        container_name,
        "--label",
        f"{_OWNERSHIP_LABEL}={container_name}",
        "--pull",
        "never",
        "--read-only",
        "--network",
        "none",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        *capability_arguments,
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "32",
        "--memory",
        "128m",
        "--cpus",
        "0.5",
        "--ipc",
        "none",
        "--log-driver",
        "none",
        "--tmpfs",
        "/credential-store:rw,nosuid,nodev,noexec,uid=0,gid=0,mode=0711,size=4m",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700,size=4m",
        image_content_id,
        "python3",
        "-I",
        "-c",
        _AGENT_WAIT_SCRIPT,
    )


def run_oauth_container_capability_proof(
    *,
    docker: IsolatedDockerClient,
    container_name: str,
    image_content_id: str,
) -> OAuthContainerCapabilityEvidence:
    """Run one disposable proof without credentials, network, or provider binaries."""

    if OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES != _FROZEN_ROOT_CAPABILITIES:
        raise OAuthContainerCapabilityProofFailed("the approved root capability set changed")
    create_arguments = build_capability_proof_container_arguments(
        container_name=container_name,
        image_content_id=image_content_id,
    )
    expected_identity = ExpectedContainerIdentity(
        name=container_name,
        image_content_id=image_content_id,
        ownership_label_key=_OWNERSHIP_LABEL,
        ownership_label_value=container_name,
    )
    container_id: str | None = None
    try:
        container_id = docker.create_container(*create_arguments)
        started = docker.run("start", container_id, check=False)
        _require_success(started, label="container start", allow_stdout=True)
        if started.stdout.strip() != container_id:
            raise OAuthContainerCapabilityProofFailed(
                "container start returned a different identity"
            )

        host_config = docker.run(
            "container",
            "inspect",
            "--format",
            "{{json .HostConfig}}",
            container_id,
            check=False,
        )
        _require_success(
            host_config,
            label="authoritative HostConfig inspection",
            allow_stdout=True,
        )
        mounts = docker.run(
            "container",
            "inspect",
            "--format",
            "{{json .Mounts}}",
            container_id,
            check=False,
        )
        _require_success(
            mounts,
            label="authoritative mount inspection",
            allow_stdout=True,
        )
        if not _authoritative_container_security_is_exact(
            host_config=_strict_json(host_config.stdout),
            mounts=_strict_json(mounts.stdout),
        ):
            raise OAuthContainerCapabilityProofFailed(
                "authoritative container security inspection was not exact"
            )

        root_and_agent = docker.run(
            "exec",
            "--user",
            "0:0",
            container_id,
            "python3",
            "-I",
            "-c",
            _ROOT_AND_AGENT_STATUS_SCRIPT,
            _PREPARE_STORE_SCRIPT,
            check=False,
        )
        _require_success(root_and_agent, label="root and Agent status", allow_stdout=True)
        _require_root_and_agent_status(_strict_json(root_and_agent.stdout))

        provider_role = docker.run(
            "exec",
            "--user",
            "10001:10001",
            container_id,
            "python3",
            "-I",
            "-c",
            _PROVIDER_ROLE_STATUS_SCRIPT,
            check=False,
        )
        _require_success(provider_role, label="provider-role status", allow_stdout=True)
        _require_provider_role_status(_strict_json(provider_role.stdout))
        evidence = OAuthContainerCapabilityEvidence()
    finally:
        try:
            removed = docker.force_remove_container(
                container_id,
                fallback_identity=expected_identity,
            )
        except BaseException as error:
            raise OAuthContainerCapabilityProofFailed(
                "proof container cleanup is unproven"
            ) from error
        if removed is not True:
            raise OAuthContainerCapabilityProofFailed("proof container cleanup is unproven")
    return evidence


def run_local_oauth_container_capability_proof() -> OAuthContainerCapabilityEvidence:
    """Resolve the pinned local image and execute the credential-free live proof."""

    with tempfile.TemporaryDirectory(prefix="aml-oauth-capability-proof-") as directory:
        docker = IsolatedDockerClient(Path(directory) / "docker-client")
        image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
        if (
            image is None
            or image.content_id != CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID
            or image.platform != TARGET_PLATFORM
        ):
            raise OAuthContainerCapabilityProofFailed(
                "the pinned local provider image is unavailable"
            )
        return run_oauth_container_capability_proof(
            docker=docker,
            container_name=f"aml-oauth-cap-proof-{uuid.uuid4().hex[:12]}",
            image_content_id=image.content_id,
        )


def main() -> int:
    """Emit only a fixed-schema, secret-free PASS or failure classification."""

    try:
        evidence = run_local_oauth_container_capability_proof()
    except Exception:
        print(
            json.dumps(
                {
                    "failure_kind": "capability_proof_unavailable",
                    "schema_version": _SCHEMA_VERSION,
                    "status": "FAILED",
                },
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        return 1
    print(json.dumps(evidence.to_payload(), sort_keys=True, separators=(",", ":")))
    return 0


def _require_success(
    result: subprocess.CompletedProcess[str],
    *,
    label: str,
    allow_stdout: bool = False,
) -> None:
    if (
        getattr(result, "returncode", None) != 0
        or getattr(result, "stderr", None) != ""
        or (allow_stdout is False and getattr(result, "stdout", None) != "")
    ):
        raise OAuthContainerCapabilityProofFailed(f"{label} failed")
    if allow_stdout and (
        type(result.stdout) is not str
        or not result.stdout
        or len(result.stdout.encode("utf-8")) > _MAXIMUM_STATUS_CAPTURE_BYTES
    ):
        raise OAuthContainerCapabilityProofFailed(f"{label} returned invalid evidence")


def _strict_json(raw: str) -> object:
    def object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        value: dict[str, object] = {}
        for key, item in pairs:
            if key in value:
                raise OAuthContainerCapabilityProofFailed(
                    "capability evidence contained duplicate fields"
                )
            value[key] = item
        return value

    try:
        return json.loads(raw, object_pairs_hook=object_pairs)
    except (TypeError, ValueError) as error:
        if isinstance(error, OAuthContainerCapabilityProofFailed):
            raise
        raise OAuthContainerCapabilityProofFailed(
            "capability evidence was not strict JSON"
        ) from error


def _require_root_and_agent_status(value: object) -> None:
    if type(value) is not dict or set(value) != {"agent", "root"}:
        raise OAuthContainerCapabilityProofFailed(
            "root and Agent capability evidence changed shape"
        )
    agent = _require_status(value["agent"], include_bounding=False)
    root = _require_status(value["root"], include_bounding=True)
    if agent != {
        "uid": 10001,
        "gid": 10001,
        "permitted": 0,
        "effective": 0,
    }:
        raise OAuthContainerCapabilityProofFailed(
            "the Agent process retained permitted or effective capabilities"
        )
    if root != {
        "uid": 0,
        "gid": 0,
        "permitted": _FROZEN_ROOT_CAPABILITY_MASK,
        "effective": _FROZEN_ROOT_CAPABILITY_MASK,
        "bounding": _FROZEN_ROOT_CAPABILITY_MASK,
    }:
        raise OAuthContainerCapabilityProofFailed("the root exec capability set was not exact")


def _authoritative_container_security_is_exact(
    *,
    host_config: object,
    mounts: object,
) -> bool:
    if type(host_config) is not dict or type(mounts) is not list:
        return False
    if any(type(mount) is not dict or mount.get("Type") == "bind" for mount in mounts):
        return False
    return (
        host_config.get("Binds") is None
        and host_config.get("CapAdd") == list(_FROZEN_INSPECTED_ROOT_CAPABILITIES)
        and host_config.get("CapDrop") == ["ALL"]
        and host_config.get("NetworkMode") == "none"
        and host_config.get("Privileged") is False
        and host_config.get("ReadonlyRootfs") is True
        and _no_new_privileges_is_exact(host_config.get("SecurityOpt"))
    )


def _no_new_privileges_is_exact(value: object) -> bool:
    return (
        type(value) is list and len(value) == 1 and value[0] in _INSPECTED_NO_NEW_PRIVILEGES_OPTIONS
    )


def _require_provider_role_status(value: object) -> None:
    provider = _require_status(value, include_bounding=False)
    if provider != {
        "uid": 10001,
        "gid": 10001,
        "permitted": 0,
        "effective": 0,
    }:
        raise OAuthContainerCapabilityProofFailed(
            "the provider-role process retained permitted or effective capabilities"
        )


def _require_status(value: object, *, include_bounding: bool) -> dict[str, int]:
    expected_fields = {"uid", "gid", "permitted", "effective"}
    if include_bounding:
        expected_fields.add("bounding")
    if type(value) is not dict or set(value) != expected_fields:
        raise OAuthContainerCapabilityProofFailed("process capability evidence changed shape")
    if any(type(item) is not int or item < 0 for item in value.values()):
        raise OAuthContainerCapabilityProofFailed(
            "process capability evidence contained invalid values"
        )
    return value


if __name__ == "__main__":
    raise SystemExit(main())
