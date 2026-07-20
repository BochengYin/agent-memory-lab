"""Credential-free Claude Code declared-gateways feasibility harness.

This module deliberately stops before credential materialization.  It prepares
the disposable container and provider command contracts that a later,
explicitly authorized OAuth check will use, while its executable probe is
limited to ``claude --version`` and ``claude auth status --json``.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, fields
from pathlib import Path
from uuid import UUID, uuid4

from tools.feasibility_checks._support.agent_container_seal_boundary import (
    AgentContainerSealBoundary,
)
from tools.feasibility_checks._support.atomic_declared_gateway import (
    ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
    GATEWAY_ATTEMPT_SCHEMA_VERSION,
    MODEL_GATEWAY_PORT,
    OAUTH_GATEWAY_PORT,
    AtomicGatewayKind,
    AtomicGatewaySubstrateEvidence,
    run_credential_free_atomic_gateway_probe,
)
from tools.feasibility_checks._support.controlled_dns_forwarder import (
    ControlledDnsProbeEvidence,
    build_agent_controlled_dns_arguments,
    run_credential_free_controlled_dns_probe,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    IsolatedDockerClient,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.credential_store import (  # noqa: E501
    CLAUDE_CONFIG_DIRECTORY,
    CLAUDE_CREDENTIAL_PATH,
    CLAUDE_CREDENTIAL_STORE_ROOT_CAPABILITIES,
    CLAUDE_CREDENTIAL_STORE_TMPFS_OPTIONS,
    PRODUCTION_CLAUDE_CREDENTIAL_STORE,
    ClaudeCredentialStoreAction,
    build_claude_credential_store_exec_arguments,
)

CHECK_NAME = "container_execution_claude_declared_gateways_refresh"
SCHEMA_VERSION = "agent-memory-lab.claude-declared-gateways-refresh/v1"
PINNED_CLAUDE_VERSION = "2.1.185"
PINNED_CODEX_VERSION = "0.144.1"
EXPECTED_CLAUDE_VERSION_OUTPUT = f"{PINNED_CLAUDE_VERSION} (Claude Code)"
PINNED_IMAGE = (
    "agent-memory-lab-provider-cli-feasibility:"
    f"claude-{PINNED_CLAUDE_VERSION}-codex-{PINNED_CODEX_VERSION}"
)
PINNED_IMAGE_CONTENT_ID = "sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc"
PINNED_IMAGE_PLATFORM = "linux/arm64"
CLAUDE_RAW_TOOL_MASK_MOUNT_OPTIONS = (
    "type=tmpfs,destination=/opt/agent-memory-lab/raw-tools,tmpfs-mode=0700,tmpfs-size=64k"
)
CLAUDE_OAUTH_OPEN_GATES = (
    "login_handoff_redirect_callback",
    "bootstrap_one_time_secret_containment",
    "credential_materialization_contract",
    "claude_model_route",
    "claude_refresh_route_and_rotation",
    "provider_session_continuity",
    "independent_agent_and_close_deadline_evidence",
    "independent_environment_close_deadline_evidence",
    "secret_free_terminal_close_evidence",
)

_OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"
_FEASIBILITY_LABEL = "agent-memory-lab.feasibility=claude-declared-gateways-refresh"
_SAFE_DOCKER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_IMAGE_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")

_CLAUDE_CREDENTIAL_FREE_PROBE_SCRIPT_TEMPLATE = r"""
'use strict';
const childProcess = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const store = __CLAUDE_CONFIG_DIRECTORY__;
const credential = __CLAUDE_CREDENTIAL_PATH__;
const outsideRoots = ['/home/agent', '/workspace', '/tmp'];
const providerEnvironmentNames = [
  'ANTHROPIC_API_KEY',
  'ANTHROPIC_AUTH_TOKEN',
  'CLAUDE_CODE_OAUTH_TOKEN',
  'OPENAI_API_KEY',
  'OPENAI_ACCESS_TOKEN',
  'CODEX_API_KEY',
];

function modeOf(stat) { return stat.mode & 0o777; }
function isAbsent(target) {
  try {
    fs.lstatSync(target);
    return false;
  } catch (error) {
    if (error && error.code === 'ENOENT') return true;
    throw error;
  }
}
function privateStore() {
  const stat = fs.lstatSync(store);
  return stat.isDirectory() && !stat.isSymbolicLink() &&
    stat.uid === 10001 && modeOf(stat) === 0o700;
}
function agentPrivilegeCapabilitySetsEmpty() {
  const status = fs.readFileSync('/proc/self/status', 'utf8');
  return ['CapInh', 'CapPrm', 'CapEff', 'CapAmb'].every(name => {
    const match = status.match(new RegExp('^' + name + ':\\s+([0-9a-fA-F]+)$', 'm'));
    return match !== null && BigInt('0x' + match[1]) === 0n;
  });
}
function updateField(digest, value) {
  const bytes = Buffer.from(String(value), 'utf8');
  const size = Buffer.alloc(8);
  size.writeBigUInt64BE(BigInt(bytes.length));
  digest.update(size);
  digest.update(bytes);
}
function hashEntry(digest, target, logicalPath) {
  const before = fs.lstatSync(target);
  if (before.isSymbolicLink()) throw new Error();
  updateField(digest, logicalPath);
  updateField(digest, before.mode);
  updateField(digest, before.uid);
  updateField(digest, before.gid);
  updateField(digest, before.dev);
  updateField(digest, before.ino);
  updateField(digest, before.nlink);
  updateField(digest, before.mtimeMs);
  updateField(digest, before.ctimeMs);
  if (before.isDirectory()) {
    updateField(digest, 'directory');
    const descriptor = fs.openSync(
      target,
      fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | fs.constants.O_NOFOLLOW,
    );
    try {
      const opened = fs.fstatSync(descriptor);
      if (!opened.isDirectory() || !unchangedStat(before, opened)) throw new Error();
      const descriptorPath = '/proc/self/fd/' + descriptor;
      const entries = fs.readdirSync(descriptorPath).sort();
      for (const entry of entries) {
        if (entry === '.' || entry === '..' || entry.includes('\0')) throw new Error();
        hashEntry(
          digest,
          path.join(descriptorPath, entry),
          logicalPath + '/' + entry,
        );
      }
      const afterDescriptor = fs.fstatSync(descriptor);
      const afterPath = fs.lstatSync(target);
      if (!unchangedStat(opened, afterDescriptor) ||
          !unchangedStat(opened, afterPath)) throw new Error();
    } finally {
      fs.closeSync(descriptor);
    }
    return;
  }
  if (!before.isFile()) throw new Error();
  updateField(digest, 'file');
  updateField(digest, before.size);
  const descriptor = fs.openSync(
    target,
    fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW,
  );
  try {
    const opened = fs.fstatSync(descriptor);
    if (!opened.isFile() || !unchangedStat(before, opened)) throw new Error();
    const content = fs.readFileSync(descriptor);
    const afterDescriptor = fs.fstatSync(descriptor);
    const afterPath = fs.lstatSync(target);
    if (content.length !== opened.size ||
        !unchangedStat(opened, afterDescriptor) ||
        !unchangedStat(opened, afterPath)) throw new Error();
    digest.update(content);
  } finally {
    fs.closeSync(descriptor);
  }
}
function unchangedStat(before, after) {
  return before.dev === after.dev && before.ino === after.ino &&
    before.mode === after.mode && before.uid === after.uid &&
    before.gid === after.gid && before.nlink === after.nlink &&
    before.size === after.size && before.mtimeMs === after.mtimeMs &&
    before.ctimeMs === after.ctimeMs;
}
function outsideSnapshot() {
  const digest = crypto.createHash('sha256');
  for (const root of outsideRoots) hashEntry(digest, root, root);
  return digest.digest('hex');
}
function exactLoggedOutStatus(completed) {
  if (completed.error || completed.signal !== null || completed.status !== 1 ||
      completed.stderr !== '') return false;
  let value;
  try { value = JSON.parse(completed.stdout); } catch (_error) { return false; }
  return value !== null && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).sort().join(',') === 'apiProvider,authMethod,loggedIn' &&
    value.loggedIn === false && value.authMethod === 'none' &&
    value.apiProvider === 'firstParty';
}

const evidence = {
  agent_privilege_capability_sets_empty: false,
  auth_status_logged_out: false,
  claude_version_matches: false,
  credential_absent_after: false,
  credential_absent_before: false,
  credential_store_private: false,
  outside_writable_roots_unchanged: false,
  provider_environment_absent: false,
};
try {
  try {
    fs.mkdirSync(store, {mode: 0o700});
    fs.chmodSync(store, 0o700);
  } catch (error) {
    if (!error || error.code !== 'EEXIST') throw error;
  }
  evidence.credential_store_private = privateStore();
  evidence.agent_privilege_capability_sets_empty =
    agentPrivilegeCapabilitySetsEmpty();
  evidence.credential_absent_before = isAbsent(credential);
  evidence.provider_environment_absent = providerEnvironmentNames.every(
    name => !Object.prototype.hasOwnProperty.call(process.env, name),
  );
  const outsideBefore = outsideSnapshot();
  const version = childProcess.spawnSync('claude', ['--version'], {
    encoding: 'utf8', timeout: 10000, maxBuffer: 1024 * 1024,
  });
  evidence.claude_version_matches = !version.error && version.signal === null &&
    version.status === 0 && version.stderr === '' &&
    version.stdout.trim() === __EXPECTED_CLAUDE_VERSION_OUTPUT__;
  const status = childProcess.spawnSync('claude', ['auth', 'status', '--json'], {
    encoding: 'utf8', timeout: 10000, maxBuffer: 1024 * 1024,
  });
  evidence.auth_status_logged_out = exactLoggedOutStatus(status);
  evidence.credential_absent_after = isAbsent(credential);
  evidence.outside_writable_roots_unchanged = outsideBefore === outsideSnapshot();
  evidence.credential_store_private = evidence.credential_store_private && privateStore();
} catch (_error) {}
process.stdout.write(JSON.stringify(evidence));
""".strip()
_CLAUDE_CREDENTIAL_FREE_PROBE_SCRIPT = (
    _CLAUDE_CREDENTIAL_FREE_PROBE_SCRIPT_TEMPLATE.replace(
        "__CLAUDE_CONFIG_DIRECTORY__",
        json.dumps(CLAUDE_CONFIG_DIRECTORY),
    )
    .replace(
        "__CLAUDE_CREDENTIAL_PATH__",
        json.dumps(CLAUDE_CREDENTIAL_PATH),
    )
    .replace(
        "__EXPECTED_CLAUDE_VERSION_OUTPUT__",
        json.dumps(EXPECTED_CLAUDE_VERSION_OUTPUT),
    )
)

_PROBE_FIELDS = frozenset(
    {
        "agent_privilege_capability_sets_empty",
        "auth_status_logged_out",
        "claude_version_matches",
        "credential_absent_after",
        "credential_absent_before",
        "credential_store_private",
        "outside_writable_roots_unchanged",
        "provider_environment_absent",
    }
)


@dataclass(frozen=True)
class ClaudeCredentialFreeProbeEvidence:
    """Fixed-schema evidence from commands that cannot authenticate or call a model."""

    agent_privilege_capability_sets_empty: bool
    auth_status_logged_out: bool
    claude_version_matches: bool
    credential_absent_after: bool
    credential_absent_before: bool
    credential_store_private: bool
    outside_writable_roots_unchanged: bool
    provider_environment_absent: bool

    def __post_init__(self) -> None:
        if any(type(getattr(self, name)) is not bool for name in _PROBE_FIELDS):
            raise ValueError("Claude credential-free probe fields must be exact booleans")


@dataclass(frozen=True)
class ClaudeCredentialFreeContainerEvidence:
    """Terminal evidence for the disposable, unauthenticated Claude container."""

    probe: ClaudeCredentialFreeProbeEvidence
    device_write_lockdown_proven: bool
    active_process_count_at_seal: int
    host_credential_source_absent: bool
    container_removed: bool

    def __post_init__(self) -> None:
        if not isinstance(self.probe, ClaudeCredentialFreeProbeEvidence):
            raise TypeError("probe must be ClaudeCredentialFreeProbeEvidence")
        for name in (
            "device_write_lockdown_proven",
            "host_credential_source_absent",
            "container_removed",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")
        if (
            type(self.active_process_count_at_seal) is not int
            or self.active_process_count_at_seal < 0
        ):
            raise ValueError("active_process_count_at_seal must be a non-negative integer")


@dataclass(frozen=True)
class ClaudeCredentialFreeHarnessEvidence:
    """Passed free substrates plus an explicit, still-open OAuth gate."""

    container: ClaudeCredentialFreeContainerEvidence
    shared_atomic_gateway_substrate_proven: bool
    controlled_dns_lockdown_substrate_proven: bool
    oauth_refresh_gate: str
    open_gates: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.container, ClaudeCredentialFreeContainerEvidence):
            raise TypeError("container must be ClaudeCredentialFreeContainerEvidence")
        for name in (
            "shared_atomic_gateway_substrate_proven",
            "controlled_dns_lockdown_substrate_proven",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")
            if getattr(self, name) is not True:
                raise ValueError(f"{name} must be proven")
        if not _credential_free_container_is_proven(self.container):
            raise ValueError("credential-free container evidence must be proven")
        if self.oauth_refresh_gate != "OPEN":
            raise ValueError("credential-free evidence cannot close the OAuth refresh gate")
        if self.open_gates != CLAUDE_OAUTH_OPEN_GATES:
            raise ValueError("open_gates must enumerate every credential-bearing gate")


class ClaudeDeclaredGatewaysRefreshCheckFailed(RuntimeError):
    """A sanitized failure that never contains provider or credential output."""


def summarize_credential_free_harness(
    evidence: ClaudeCredentialFreeHarnessEvidence,
) -> dict[str, object]:
    """Return a fixed, secret-free summary that keeps the OAuth gate open."""

    if type(evidence) is not ClaudeCredentialFreeHarnessEvidence:
        raise TypeError("evidence must be ClaudeCredentialFreeHarnessEvidence")
    container = evidence.container
    probe = container.probe
    return {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": "credential_free_passed_oauth_open",
        "checks": {
            "agent_privilege_capability_sets_empty": (probe.agent_privilege_capability_sets_empty),
            "active_process_count_zero_at_seal": (
                type(container.active_process_count_at_seal) is int
                and container.active_process_count_at_seal == 0
            ),
            "auth_status_logged_out": probe.auth_status_logged_out,
            "claude_version_matches": probe.claude_version_matches,
            "container_removed": container.container_removed,
            "controlled_dns_lockdown_substrate_proven": (
                evidence.controlled_dns_lockdown_substrate_proven
            ),
            "credential_absent": (probe.credential_absent_before and probe.credential_absent_after),
            "credential_store_private": probe.credential_store_private,
            "device_write_lockdown_proven": container.device_write_lockdown_proven,
            "host_credential_source_absent": container.host_credential_source_absent,
            "outside_writable_roots_unchanged": probe.outside_writable_roots_unchanged,
            "provider_environment_absent": probe.provider_environment_absent,
            "shared_atomic_gateway_substrate_proven": (
                evidence.shared_atomic_gateway_substrate_proven
            ),
        },
        "oauth_refresh_gate": evidence.oauth_refresh_gate,
        "open_gates": list(evidence.open_gates),
    }


def run_credential_free_harness(
    docker: IsolatedDockerClient,
    *,
    image_content_id: str,
    container_name: str,
    close_timeout_seconds: int,
) -> ClaudeCredentialFreeHarnessEvidence:
    """Run all reusable free substrates without invoking login or a model turn."""

    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    if (
        type(close_timeout_seconds) is not int
        or close_timeout_seconds <= 0
        or close_timeout_seconds >= 7200
    ):
        raise ValueError("close_timeout_seconds must be an integer between 1 and 7199")
    container = run_credential_free_claude_container_probe(
        docker,
        container_name=container_name,
        image_content_id=image_content_id,
    )
    atomic = run_credential_free_atomic_gateway_probe(
        docker,
        image_content_id=image_content_id,
        close_timeout_seconds=close_timeout_seconds,
    )
    dns = run_credential_free_controlled_dns_probe(
        docker,
        image_content_id=image_content_id,
    )
    container_proven = _credential_free_container_is_proven(container)
    atomic_proven = _atomic_gateway_substrate_is_proven(atomic)
    dns_proven = _controlled_dns_substrate_is_proven(dns)
    if not container_proven or not atomic_proven or not dns_proven:
        raise ClaudeDeclaredGatewaysRefreshCheckFailed(
            "credential-free shared substrate evidence was incomplete"
        )
    return ClaudeCredentialFreeHarnessEvidence(
        container=container,
        shared_atomic_gateway_substrate_proven=atomic_proven,
        controlled_dns_lockdown_substrate_proven=dns_proven,
        oauth_refresh_gate="OPEN",
        open_gates=CLAUDE_OAUTH_OPEN_GATES,
    )


def run_credential_free_claude_container_probe(
    docker: IsolatedDockerClient,
    *,
    container_name: str,
    image_content_id: str,
) -> ClaudeCredentialFreeContainerEvidence:
    """Run only version/status checks and prove the container was sealed and removed."""

    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    create_arguments = build_claude_agent_container_create_arguments(
        container_name=container_name,
        image_content_id=image_content_id,
        network_name="none",
        dns_forwarder_ipv4="172.31.255.254",
    )
    host_source_absent = _host_credential_source_is_absent(
        create_arguments=create_arguments,
        docker_environment=docker.subprocess_environment(),
    )
    container_id: str | None = None
    probe: ClaudeCredentialFreeProbeEvidence | None = None
    active_process_count: int | None = None
    device_lockdown_proven = False
    failure = False
    try:
        container_id = docker.create_container(*create_arguments)
        docker.run("start", container_id)
        initialization = docker.run(
            *build_claude_credential_store_exec_arguments(
                container_name=container_name,
                command=PRODUCTION_CLAUDE_CREDENTIAL_STORE.command(
                    ClaudeCredentialStoreAction.INITIALIZE
                ),
            ),
            check=False,
            timeout_seconds=10.0,
        )
        if (
            initialization.returncode != 0
            or initialization.stderr
            or initialization.stdout != '{"initialized":true}'
        ):
            raise ValueError
        seal_boundary = AgentContainerSealBoundary(
            docker=docker,
            container_name=container_name,
        )
        device_evidence = seal_boundary.verify_device_write_lockdown(timeout_seconds=10.0)
        device_lockdown_proven = all(
            (
                device_evidence.dev_shm_absent,
                device_evidence.dev_write_denied,
                device_evidence.dev_mqueue_write_denied,
            )
        )
        completed = docker.run(
            *build_claude_credential_free_probe_arguments(container_name=container_name),
            check=False,
            timeout_seconds=25.0,
        )
        if completed.returncode != 0 or completed.stderr:
            raise ValueError
        probe = parse_claude_credential_free_probe_output(completed.stdout)
        if not all(getattr(probe, name) is True for name in _PROBE_FIELDS):
            raise ValueError
        active_process_count = seal_boundary.observe_processes(
            timeout_seconds=10.0
        ).active_process_count
        if active_process_count != 0 or not host_source_absent or not device_lockdown_proven:
            raise ValueError
    except BaseException:
        failure = True

    try:
        container_removed = docker.force_remove_container(
            container_id,
            fallback_identity=ExpectedContainerIdentity(
                name=container_name,
                image_content_id=image_content_id,
                ownership_label_key=_OWNERSHIP_LABEL_KEY,
                ownership_label_value=container_name,
            ),
        )
    except BaseException:
        container_removed = False
    if not container_removed:
        raise ClaudeDeclaredGatewaysRefreshCheckFailed(
            "credential-free Claude container cleanup was unproven"
        ) from None
    if failure or probe is None or active_process_count is None:
        raise ClaudeDeclaredGatewaysRefreshCheckFailed(
            "credential-free Claude container probe failed"
        ) from None
    return ClaudeCredentialFreeContainerEvidence(
        probe=probe,
        device_write_lockdown_proven=device_lockdown_proven,
        active_process_count_at_seal=active_process_count,
        host_credential_source_absent=host_source_absent,
        container_removed=container_removed,
    )


def build_claude_credential_free_probe_arguments(*, container_name: str) -> tuple[str, ...]:
    """Build an in-container parser so raw provider output never crosses the seam."""

    _require_safe_docker_name(container_name, label="container_name")
    return (
        "exec",
        "--user",
        "10001:10001",
        container_name,
        "node",
        "-e",
        _CLAUDE_CREDENTIAL_FREE_PROBE_SCRIPT,
    )


def parse_claude_credential_free_probe_output(
    serialized_evidence: str,
) -> ClaudeCredentialFreeProbeEvidence:
    """Parse only the fixed booleans emitted by the in-container probe."""

    if type(serialized_evidence) is not str:
        raise TypeError("serialized_evidence must be a string")
    try:
        value = json.loads(serialized_evidence)
    except json.JSONDecodeError:
        raise ValueError("Claude credential-free probe evidence is invalid") from None
    if (
        not isinstance(value, dict)
        or set(value) != _PROBE_FIELDS
        or any(type(field_value) is not bool for field_value in value.values())
    ):
        raise ValueError("Claude credential-free probe evidence is invalid")
    return ClaudeCredentialFreeProbeEvidence(**value)


def build_claude_attempt_exec_arguments(
    *,
    container_name: str,
    model_gateway_name: str,
    oauth_gateway_name: str,
    session_id: UUID,
    attempt_number: int,
    prompt: str,
) -> tuple[str, ...]:
    """Build one tool-free provider turn for a two-Attempt feasibility check."""

    for value, label in (
        (container_name, "container_name"),
        (model_gateway_name, "model_gateway_name"),
        (oauth_gateway_name, "oauth_gateway_name"),
    ):
        _require_safe_docker_name(value, label=label)
    if model_gateway_name == oauth_gateway_name:
        raise ValueError("model and OAuth gateway names must be distinct")
    if type(session_id) is not UUID or session_id.version != 4:
        raise ValueError("session_id must be one UUIDv4")
    if type(attempt_number) is not int or attempt_number not in {1, 2}:
        raise ValueError("attempt_number must be 1 or 2")
    if not isinstance(prompt, str) or not prompt or "\x00" in prompt or len(prompt) > 65_536:
        raise ValueError("prompt must be one non-empty bounded string")

    model_base = f"http://{model_gateway_name}:{MODEL_GATEWAY_PORT}"
    oauth_proxy = f"http://{oauth_gateway_name}:{OAUTH_GATEWAY_PORT}"
    session_arguments = (
        ("--session-id", str(session_id)) if attempt_number == 1 else ("--resume", str(session_id))
    )
    return (
        "exec",
        "--workdir",
        "/workspace",
        "--env",
        f"ANTHROPIC_BASE_URL={model_base}",
        "--env",
        f"HTTPS_PROXY={oauth_proxy}",
        "--env",
        f"HTTP_PROXY={oauth_proxy}",
        "--env",
        f"NO_PROXY={model_gateway_name}",
        "--env",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
        "--env",
        "DISABLE_AUTOUPDATER=1",
        container_name,
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--tools",
        "",
        *session_arguments,
        prompt,
    )


def build_claude_subscription_login_arguments(
    *,
    container_name: str,
    oauth_gateway_name: str,
) -> tuple[str, ...]:
    """Build, but never automatically run, the official subscription login."""

    _require_safe_docker_name(container_name, label="container_name")
    _require_safe_docker_name(oauth_gateway_name, label="oauth_gateway_name")
    proxy = f"http://{oauth_gateway_name}:{OAUTH_GATEWAY_PORT}"
    return (
        "exec",
        "--interactive",
        "--env",
        f"HTTPS_PROXY={proxy}",
        "--env",
        f"HTTP_PROXY={proxy}",
        container_name,
        "claude",
        "auth",
        "login",
        "--claudeai",
    )


def build_claude_agent_container_create_arguments(
    *,
    container_name: str,
    image_content_id: str,
    network_name: str,
    dns_forwarder_ipv4: str,
    raw_tool_mask_mount_options: str | None = None,
) -> tuple[str, ...]:
    """Build the isolated per-CodingTask container without host mounts."""

    _require_safe_docker_name(container_name, label="container_name")
    _require_image_content_id(image_content_id)
    _require_safe_docker_name(network_name, label="network_name")
    if raw_tool_mask_mount_options not in {
        None,
        CLAUDE_RAW_TOOL_MASK_MOUNT_OPTIONS,
    }:
        raise ValueError("raw_tool_mask_mount_options is invalid")
    dns_arguments = build_agent_controlled_dns_arguments(dns_forwarder_ipv4)
    raw_tool_mask_arguments = (
        () if raw_tool_mask_mount_options is None else ("--mount", raw_tool_mask_mount_options)
    )
    return (
        "create",
        "--name",
        container_name,
        "--label",
        _FEASIBILITY_LABEL,
        "--label",
        f"{_OWNERSHIP_LABEL_KEY}={container_name}",
        "--pull",
        "never",
        "--read-only",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        *(
            argument
            for capability in CLAUDE_CREDENTIAL_STORE_ROOT_CAPABILITIES
            for argument in ("--cap-add", capability)
        ),
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "128",
        "--memory",
        "512m",
        "--cpus",
        "1",
        "--log-driver",
        "none",
        "--ipc",
        "none",
        "--network",
        network_name,
        *dns_arguments,
        "--tmpfs",
        "/home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
        "--tmpfs",
        "/workspace:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
        "--tmpfs",
        CLAUDE_CREDENTIAL_STORE_TMPFS_OPTIONS,
        "--tmpfs",
        "/dev/mqueue:ro,nosuid,nodev,noexec,mode=0555",
        *raw_tool_mask_arguments,
        "--env",
        "HOME=/home/agent",
        "--env",
        f"CLAUDE_CONFIG_DIR={CLAUDE_CONFIG_DIRECTORY}",
        "--env",
        f"CLAUDE_SECURESTORAGE_CONFIG_DIR={CLAUDE_CONFIG_DIRECTORY}",
        "--workdir",
        "/workspace",
        image_content_id,
        "node",
        "-e",
        "setInterval(() => {}, 2147483647);",
    )


def _require_safe_docker_name(value: str, *, label: str) -> None:
    if not isinstance(value, str) or _SAFE_DOCKER_NAME.fullmatch(value) is None:
        raise ValueError(f"{label} must be one safe Docker name")


def _require_image_content_id(value: str) -> None:
    if not isinstance(value, str) or _IMAGE_CONTENT_ID.fullmatch(value) is None:
        raise ValueError("image_content_id must be one immutable sha256 content id")


def _host_credential_source_is_absent(
    *,
    create_arguments: tuple[str, ...],
    docker_environment: dict[str, str],
) -> bool:
    forbidden_options = {"--mount", "--volume", "-v"}
    forbidden_environment_names = {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "OPENAI_API_KEY",
        "OPENAI_ACCESS_TOKEN",
        "CODEX_API_KEY",
    }
    if any(option in create_arguments for option in forbidden_options):
        return False
    if forbidden_environment_names.intersection(docker_environment):
        return False
    joined = "\n".join(create_arguments)
    return all(
        marker not in joined
        for marker in (
            "/Users/",
            "~/.claude",
            "accessToken",
            "refreshToken",
            *forbidden_environment_names,
        )
    )


def _credential_free_container_is_proven(
    evidence: ClaudeCredentialFreeContainerEvidence,
) -> bool:
    if type(evidence) is not ClaudeCredentialFreeContainerEvidence:
        return False
    return (
        all(getattr(evidence.probe, name) is True for name in _PROBE_FIELDS)
        and evidence.device_write_lockdown_proven is True
        and type(evidence.active_process_count_at_seal) is int
        and evidence.active_process_count_at_seal == 0
        and evidence.host_credential_source_absent is True
        and evidence.container_removed is True
    )


def _atomic_gateway_substrate_is_proven(
    evidence: AtomicGatewaySubstrateEvidence,
) -> bool:
    if type(evidence) is not AtomicGatewaySubstrateEvidence:
        return False
    required_booleans = (
        evidence.one_shared_gateway_deployment,
        evidence.direct_model_route_denied,
        evidence.direct_oauth_route_denied,
        evidence.general_network_denied,
        evidence.gateway_removed,
        evidence.usage_source_removed,
        evidence.agent_removed,
        evidence.networks_removed,
        *evidence.atomic_revoke_proven_for_attempts,
        *evidence.model_wrong_path_denied_for_attempts,
        *evidence.model_wrong_method_denied_for_attempts,
        *evidence.oauth_wrong_authority_denied_for_attempts,
    )
    if any(value is not True for value in required_booleans):
        return False
    if (
        evidence.attempt_ids != ("attempt-1", "attempt-2")
        or len(evidence.attempt_pairs) != 2
        or len(evidence.model_attempts) != 2
        or len(evidence.oauth_attempts) != 2
    ):
        return False
    for ordinal, pair in enumerate(evidence.attempt_pairs, start=1):
        attempt_id = f"attempt-{ordinal}"
        if (
            pair.schema_version != ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION
            or pair.attempt_id != attempt_id
            or pair.grant_state != "REVOKED"
            or pair.grant_transitions != ("ACTIVE", "REVOKING", "REVOKED")
            or pair.model is not evidence.model_attempts[ordinal - 1]
            or pair.oauth is not evidence.oauth_attempts[ordinal - 1]
        ):
            return False
        for surface, expected_kind in (
            (pair.model, AtomicGatewayKind.MODEL),
            (pair.oauth, AtomicGatewayKind.OAUTH),
        ):
            if (
                surface.schema_version != GATEWAY_ATTEMPT_SCHEMA_VERSION
                or surface.gateway_kind is not expected_kind
                or surface.attempt_id != attempt_id
                or surface.grant_transitions != ("ACTIVE", "REVOKING", "REVOKED")
                or surface.active_request_count_at_seal != 0
                or surface.streams_drained is not True
                or surface.sealed is not True
            ):
                return False
        if (
            pair.model.usage_event_count != 2
            or pair.model.late_usage_count != 1
            or pair.model.cancelled_inflight_request_count < 1
            or pair.oauth.usage_event_count != 0
            or pair.oauth.late_usage_count != 0
        ):
            return False
    return True


def _controlled_dns_substrate_is_proven(evidence: ControlledDnsProbeEvidence) -> bool:
    if type(evidence) is not ControlledDnsProbeEvidence:
        return False
    values = {field.name: getattr(evidence, field.name) for field in fields(evidence)}
    denied_count = values.pop("denied_query_count_after_lockdown", None)
    return (
        type(denied_count) is int
        and denied_count >= 5
        and bool(values)
        and all(value is True for value in values.values())
    )


def main(argv: list[str] | None = None) -> int:
    """Run only credential-free checks; OAuth remains explicitly open."""

    arguments = sys.argv[1:] if argv is None else argv
    if arguments:
        return _emit_terminal_result(
            {
                "schema_version": SCHEMA_VERSION,
                "check": CHECK_NAME,
                "status": "blocked",
                "gate": "unsupported_arguments",
            },
            2,
        )
    docker_executable = shutil.which("docker")
    if docker_executable is None:
        return _emit_terminal_result(
            {
                "schema_version": SCHEMA_VERSION,
                "check": CHECK_NAME,
                "status": "blocked",
                "gate": "docker_cli_missing",
            },
            2,
        )
    try:
        with tempfile.TemporaryDirectory(prefix="aml-claude-gateway-client-") as directory:
            docker = IsolatedDockerClient(
                Path(directory),
                docker_executable=docker_executable,
            )
            daemon = docker.run(
                "version",
                "--format",
                "{{.Server.Version}}",
                check=False,
            )
            if daemon.returncode != 0:
                raise LookupError("docker_daemon_unavailable")
            image = docker.resolve_local_image(PINNED_IMAGE)
            if image is None:
                raise LookupError("pinned_image_missing")
            if (
                image.content_id != PINNED_IMAGE_CONTENT_ID
                or image.platform != PINNED_IMAGE_PLATFORM
            ):
                raise ValueError("pinned_image_contract_mismatch")
            evidence = run_credential_free_harness(
                docker,
                image_content_id=image.content_id,
                container_name=f"aml-claude-free-{uuid4().hex[:12]}",
                close_timeout_seconds=30,
            )
    except LookupError as error:
        return _emit_terminal_result(
            {
                "schema_version": SCHEMA_VERSION,
                "check": CHECK_NAME,
                "status": "blocked",
                "gate": str(error),
            },
            2,
        )
    except Exception:
        return _emit_terminal_result(
            {
                "schema_version": SCHEMA_VERSION,
                "check": CHECK_NAME,
                "status": "failed",
                "gate": "credential_free_probe_failed",
            },
            1,
        )
    return _emit_terminal_result(summarize_credential_free_harness(evidence), 0)


def _emit_terminal_result(payload: dict[str, object], exit_code: int) -> int:
    print(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
