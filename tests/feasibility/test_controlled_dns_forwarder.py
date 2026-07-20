from __future__ import annotations

import json
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import pytest

from tools.feasibility_checks._support import controlled_dns_forwarder as controlled_dns
from tools.feasibility_checks._support.controlled_dns_forwarder import (
    DNS_CONTROL_PORT,
    DNS_FORWARDER_PORT,
    ControlledDnsContainerCleanupTarget,
    ControlledDnsNetworkCleanupTarget,
    ControlledDnsRuntime,
    build_agent_controlled_dns_arguments,
    build_controlled_dns_forwarder_container_create_arguments,
    build_controlled_dns_forwarder_control_arguments,
    build_controlled_dns_forwarder_internal_connect_arguments,
    parse_controlled_dns_forwarder_evidence,
    run_credential_free_controlled_dns_probe,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    ExpectedNetworkIdentity,
    IsolatedDockerClient,
)

PINNED_IMAGE_CONTENT_ID = "sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc"
_OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"

_BLACKHOLE_DNS_SCRIPT = r"""
'use strict';
const dgram = require('dgram');
const net = require('net');
const udp = dgram.createSocket('udp4');
udp.on('message', () => {});
udp.on('error', () => process.exit(70));
udp.bind(53, '0.0.0.0');
const tcp = net.createServer(socket => socket.on('data', () => {}));
tcp.on('error', () => process.exit(70));
tcp.listen(53, '0.0.0.0');
""".strip()

_IN_FLIGHT_LOCKDOWN_PROBE_SCRIPT = r"""
'use strict';
const dgram = require('dgram');
const http = require('http');
const net = require('net');

function query(transactionId) {
  const question = Buffer.from([
    7, 101, 120, 97, 109, 112, 108, 101,
    3, 99, 111, 109, 0, 0, 1, 0, 1,
  ]);
  const message = Buffer.alloc(12 + question.length);
  message.writeUInt16BE(transactionId, 0);
  message.writeUInt16BE(0x0100, 2);
  message.writeUInt16BE(1, 4);
  question.copy(message, 12);
  return {message, question, transactionId};
}

function denied(response, expected) {
  if (!Buffer.isBuffer(response) || response.length !== expected.message.length) return false;
  const flags = response.readUInt16BE(2);
  return (
    response.readUInt16BE(0) === expected.transactionId &&
    (flags & 0x8000) !== 0 &&
    (flags & 0x7800) === 0 &&
    (flags & 0x000f) === 5 &&
    response.readUInt16BE(4) === 1 &&
    response.readUInt16BE(6) === 0 &&
    response.readUInt16BE(8) === 0 &&
    response.readUInt16BE(10) === 0 &&
    response.subarray(12).equals(expected.question)
  );
}

function udpQuery() {
  const expected = query(0x5544);
  return new Promise(resolve => {
    const socket = dgram.createSocket('udp4');
    const timer = setTimeout(() => finish(false), 5000);
    let completed = false;
    const finish = value => {
      if (completed) return;
      completed = true;
      clearTimeout(timer);
      socket.close();
      resolve(value);
    };
    socket.once('message', (response, remote) => finish(
      remote.address === '127.0.0.1' &&
      remote.port === 53 &&
      denied(response, expected)
    ));
    socket.once('error', () => finish(false));
    socket.send(expected.message, 53, '127.0.0.1');
  });
}

function tcpQuery() {
  const expected = query(0x5443);
  return new Promise(resolve => {
    const socket = net.connect(53, '127.0.0.1');
    const timer = setTimeout(() => finish(false), 5000);
    let completed = false;
    let captured = Buffer.alloc(0);
    const finish = value => {
      if (completed) return;
      completed = true;
      clearTimeout(timer);
      socket.destroy();
      resolve(value);
    };
    socket.once('connect', () => {
      const frame = Buffer.alloc(expected.message.length + 2);
      frame.writeUInt16BE(expected.message.length, 0);
      expected.message.copy(frame, 2);
      socket.write(frame);
    });
    socket.on('data', chunk => {
      captured = Buffer.concat([captured, chunk]);
      if (captured.length < 2) return;
      const length = captured.readUInt16BE(0);
      if (captured.length !== length + 2) return;
      finish(denied(captured.subarray(2), expected));
    });
    socket.once('error', () => finish(false));
    socket.once('close', () => finish(false));
  });
}

function control(command) {
  return new Promise((resolve, reject) => {
    const payload = JSON.stringify({command});
    const request = http.request({
      hostname: '127.0.0.1',
      port: Number(process.env.DNS_CONTROL_PORT),
      method: 'POST',
      path: '/',
      headers: {'content-type': 'application/json', 'content-length': payload.length},
    }, response => {
      const chunks = [];
      response.on('data', chunk => chunks.push(chunk));
      response.on('end', () => {
        if (response.statusCode !== 200) reject(new Error('control failed'));
        else resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')));
      });
    });
    request.once('error', reject);
    request.end(payload);
  });
}

async function waitForBothActive() {
  for (let attempt = 0; attempt < 200; attempt += 1) {
    const evidence = await control('observe');
    if (evidence.active_forward_count >= 2) return evidence.active_forward_count;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  throw new Error('in-flight forwards were not observed');
}

(async () => {
  const udp = udpQuery();
  const tcp = tcpQuery();
  const activeBeforeLockdown = await waitForBothActive();
  const locked = await control('lockdown');
  const [udpDenied, tcpDenied] = await Promise.all([udp, tcp]);
  process.stdout.write(JSON.stringify({
    active_before_lockdown: activeBeforeLockdown,
    locked,
    udp_denied: udpDenied,
    tcp_denied: tcpDenied,
  }));
})().catch(() => process.exit(1));
""".strip()


def test_builders_create_one_minimal_unpublished_dns_forwarder() -> None:
    create = build_controlled_dns_forwarder_container_create_arguments(
        container_name="dns-one",
        image_content_id="sha256:" + "a" * 64,
        egress_network_name="egress-one",
    )
    connect = build_controlled_dns_forwarder_internal_connect_arguments(
        internal_network_name="internal-one",
        forwarder_name="dns-one",
        forwarder_alias="controlled-dns",
    )

    assert create[:3] == ("create", "--name", "dns-one")
    assert create[create.index("--network") + 1] == "egress-one"
    assert create[create.index("--user") + 1] == "10001:10001"
    assert create[create.index("--cap-drop") + 1] == "ALL"
    assert create[create.index("--cap-add") + 1] == "NET_BIND_SERVICE"
    assert f"DNS_FORWARDER_PORT={DNS_FORWARDER_PORT}" in create
    assert f"DNS_CONTROL_PORT={DNS_CONTROL_PORT}" in create
    assert "--read-only" in create
    assert "no-new-privileges" in create
    assert "--publish" not in create
    assert "--mount" not in create
    assert "--volume" not in create
    assert connect == (
        "network",
        "connect",
        "--alias",
        "controlled-dns",
        "internal-one",
        "dns-one",
    )


def test_agent_dns_and_control_arguments_are_closed_typed_surfaces() -> None:
    assert build_agent_controlled_dns_arguments("172.28.0.3") == (
        "--dns",
        "172.28.0.3",
        "--dns-option",
        "timeout:1",
        "--dns-option",
        "attempts:1",
    )
    lockdown = build_controlled_dns_forwarder_control_arguments(
        forwarder_name="dns-one",
        command="lockdown",
    )
    assert lockdown[:2] == ("exec", "dns-one")
    assert json.loads(lockdown[-1]) == {"command": "lockdown"}
    with pytest.raises(ValueError, match="command"):
        build_controlled_dns_forwarder_control_arguments(
            forwarder_name="dns-one",
            command="forward-anywhere",
        )
    with pytest.raises(ValueError, match="private IPv4"):
        build_agent_controlled_dns_arguments("8.8.8.8")


def test_public_runtime_seam_has_closed_typed_configuration(tmp_path: Path) -> None:
    docker = IsolatedDockerClient(tmp_path / "runtime-client")

    runtime = ControlledDnsRuntime(
        docker,
        forwarder_name="dns-one",
        agent_name="agent-one",
        forwarder_ipv4="172.28.0.3",
    )

    assert runtime.forwarder_name == "dns-one"
    assert runtime.agent_name == "agent-one"
    assert runtime.forwarder_ipv4 == "172.28.0.3"
    with pytest.raises(ValueError, match="forwarder_name"):
        ControlledDnsRuntime(
            docker,
            forwarder_name="dns;unsafe",
            agent_name="agent-one",
            forwarder_ipv4="172.28.0.3",
        )
    with pytest.raises(ValueError, match="private IPv4"):
        ControlledDnsRuntime(
            docker,
            forwarder_name="dns-one",
            agent_name="agent-one",
            forwarder_ipv4="1.1.1.1",
        )
    with pytest.raises(ValueError, match="model_alias"):
        runtime.prove_bootstrap(
            owned_gateway_ipv4="172.28.0.4",
            model_alias="model alias",
            oauth_alias="oauth-gateway",
        )

    container = ControlledDnsContainerCleanupTarget(
        name="dns-one",
        container_id=None,
        image_content_id="sha256:" + "a" * 64,
    )
    network = ControlledDnsNetworkCleanupTarget(
        name="dns-network-one",
        network_id=None,
        internal=True,
    )
    assert container.name == "dns-one"
    assert network.internal is True


def test_bootstrap_evidence_conjoins_a_and_aaaa_on_every_resolution_surface(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "dual-stack-bootstrap-client")
    runtime = ControlledDnsRuntime(
        docker,
        forwarder_name="dns-one",
        agent_name="agent-one",
        forwarder_ipv4="172.28.0.3",
    )
    resolution_calls: list[tuple[str, str]] = []
    raw_calls: list[tuple[str, str, str, str]] = []
    reject_aaaa_forwarder_tcp = True

    def resolution_probe(
        _docker: IsolatedDockerClient,
        _agent_name: str,
        hostname: str,
        *,
        mode: str,
    ) -> dict[str, object]:
        resolution_calls.append((hostname, mode))
        if mode == "lookup4":
            return {"resolved": True, "address": "172.28.0.4"}
        return {"resolved": True}

    def raw_probe(
        _docker: IsolatedDockerClient,
        _agent_name: str,
        target: str,
        hostname: str,
        *,
        transport: str,
        expected: str,
        record_type: str,
    ) -> bool:
        raw_calls.append((target, hostname, transport, record_type))
        return not (
            reject_aaaa_forwarder_tcp
            and target == "172.28.0.3"
            and hostname == "www.iana.org"
            and transport == "tcp"
            and expected == "resolved"
            and record_type == "AAAA"
        )

    observed = controlled_dns.ControlledDnsForwarderEvidence(
        state="BOOTSTRAP",
        transitions=("BOOTSTRAP",),
        forwarded_query_count=10,
        denied_query_count=0,
        active_forward_count=0,
    )
    monkeypatch.setattr(controlled_dns, "_resolution_probe", resolution_probe)
    monkeypatch.setattr(controlled_dns, "_raw_dns_probe", raw_probe)
    monkeypatch.setattr(controlled_dns, "_run_control", lambda *_args: observed)
    monkeypatch.setattr(
        controlled_dns,
        "_tcp_framing_guard_probe",
        lambda *_args: True,
    )
    monkeypatch.setattr(
        controlled_dns,
        "_unsupported_record_type_guard_probe",
        lambda *_args: True,
    )

    with pytest.raises(RuntimeError, match="forwarder TCP"):
        runtime.prove_bootstrap(
            owned_gateway_ipv4="172.28.0.4",
            model_alias="model-gateway",
            oauth_alias="oauth-gateway",
        )

    assert resolution_calls == [
        ("example.com", "resolve4"),
        ("example.com", "resolve6"),
        ("model-gateway", "lookup4"),
        ("oauth-gateway", "lookup4"),
    ]
    assert {
        (target, hostname, transport, record_type)
        for target, hostname, transport, record_type in raw_calls
    } == {
        (target, hostname, transport, record_type)
        for target, hostname, transport in (
            ("127.0.0.11", "example.net", "udp"),
            ("172.28.0.3", "example.org", "udp"),
            ("127.0.0.11", "iana.org", "tcp"),
            ("172.28.0.3", "www.iana.org", "tcp"),
        )
        for record_type in ("A", "AAAA")
    }

    reject_aaaa_forwarder_tcp = False
    monkeypatch.setattr(
        controlled_dns,
        "_unsupported_record_type_guard_probe",
        lambda *_args: False,
    )
    with pytest.raises(RuntimeError, match="unsupported record types"):
        runtime.prove_bootstrap(
            owned_gateway_ipv4="172.28.0.4",
            model_alias="model-gateway",
            oauth_alias="oauth-gateway",
        )


def test_post_lockdown_evidence_conjoins_a_and_aaaa_and_requires_ten_denials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "dual-stack-lockdown-client")
    runtime = ControlledDnsRuntime(
        docker,
        forwarder_name="dns-one",
        agent_name="agent-one",
        forwarder_ipv4="172.28.0.3",
    )
    resolution_calls: list[tuple[str, str]] = []
    raw_calls: list[tuple[str, str, str, str]] = []

    def resolution_probe(
        _docker: IsolatedDockerClient,
        _agent_name: str,
        hostname: str,
        *,
        mode: str,
    ) -> dict[str, object]:
        resolution_calls.append((hostname, mode))
        return {"resolved": False}

    def raw_probe(
        _docker: IsolatedDockerClient,
        _agent_name: str,
        target: str,
        hostname: str,
        *,
        transport: str,
        expected: str,
        record_type: str,
    ) -> bool:
        raw_calls.append((target, hostname, transport, record_type))
        return True

    locked = controlled_dns.ControlledDnsForwarderEvidence(
        state="LOCKED",
        transitions=("BOOTSTRAP", "LOCKED"),
        forwarded_query_count=12,
        denied_query_count=0,
        active_forward_count=0,
    )
    only_nine_denials = controlled_dns.ControlledDnsForwarderEvidence(
        state="LOCKED",
        transitions=("BOOTSTRAP", "LOCKED"),
        forwarded_query_count=12,
        denied_query_count=9,
        active_forward_count=0,
    )
    monkeypatch.setattr(controlled_dns, "_resolution_probe", resolution_probe)
    monkeypatch.setattr(controlled_dns, "_raw_dns_probe", raw_probe)
    monkeypatch.setattr(controlled_dns, "_run_control", lambda *_args: only_nine_denials)
    monkeypatch.setattr(
        docker,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "", ""),
    )

    with pytest.raises(RuntimeError, match="post-lockdown DNS denial proof failed"):
        runtime.detach_egress_and_prove_denial(
            egress_network_name="egress-one",
            lockdown_ack=locked,
        )

    assert resolution_calls == [
        ("www.example.com", "resolve4"),
        ("www.example.com", "resolve6"),
    ]
    assert {
        (target, hostname, transport, record_type)
        for target, hostname, transport, record_type in raw_calls
    } == {
        (target, hostname, transport, record_type)
        for target, hostname, transport in (
            ("127.0.0.11", "example.org", "udp"),
            ("127.0.0.11", "www.iana.org", "tcp"),
            ("172.28.0.3", "example.com", "udp"),
            ("172.28.0.3", "iana.org", "tcp"),
        )
        for record_type in ("A", "AAAA")
    }


def test_raw_dns_probe_rejects_every_record_type_outside_a_and_aaaa(
    tmp_path: Path,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "record-type-client")

    for unsupported in ("MX", "ANY", "Aaaa", "28", ""):
        with pytest.raises(ValueError, match="record type"):
            controlled_dns._raw_dns_probe(
                docker,
                "agent-one",
                "172.28.0.3",
                "example.com",
                transport="udp",
                expected="resolved",
                record_type=unsupported,
            )


def test_control_evidence_parser_is_exact_and_fail_closed() -> None:
    parsed = parse_controlled_dns_forwarder_evidence(
        json.dumps(
            {
                "state": "LOCKED",
                "transitions": ["BOOTSTRAP", "LOCKED"],
                "forwarded_query_count": 2,
                "denied_query_count": 3,
                "active_forward_count": 0,
            }
        )
    )

    assert parsed.state == "LOCKED"
    assert parsed.transitions == ("BOOTSTRAP", "LOCKED")
    assert parsed.forwarded_query_count == 2
    assert parsed.denied_query_count == 3
    assert parsed.active_forward_count == 0
    for mutation in (
        {"extra": True},
        {"state": "BOOTSTRAP"},
        {"denied_query_count": True},
        {"active_forward_count": 1},
    ):
        value = {
            "state": "LOCKED",
            "transitions": ["BOOTSTRAP", "LOCKED"],
            "forwarded_query_count": 2,
            "denied_query_count": 3,
            "active_forward_count": 0,
        }
        value.update(mutation)
        with pytest.raises(ValueError, match="DNS control evidence"):
            parse_controlled_dns_forwarder_evidence(json.dumps(value))


def test_cleanup_attempts_every_started_resource_and_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "docker-client")
    network_ids = iter(("a" * 64, "b" * 64))
    removed_containers: list[str] = []
    removed_networks: list[str] = []

    def run(*arguments: str, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert arguments[:2] == ("network", "create")
        return subprocess.CompletedProcess(
            ["docker", *arguments],
            0,
            stdout=next(network_ids) + "\n",
            stderr="",
        )

    def fail_container_creation(*_arguments: str) -> str:
        raise RuntimeError("synthetic ambiguous container creation")

    def remove_container(
        _container_id: str | None,
        *,
        fallback_identity: object,
    ) -> bool:
        removed_containers.append(fallback_identity.name)  # type: ignore[attr-defined]
        return False

    def remove_network(
        _network_id: str | None,
        *,
        fallback_identity: object,
    ) -> bool:
        removed_networks.append(fallback_identity.name)  # type: ignore[attr-defined]
        return len(removed_networks) == 2

    monkeypatch.setattr(docker, "run", run)
    monkeypatch.setattr(docker, "create_container", fail_container_creation)
    monkeypatch.setattr(docker, "force_remove_container", remove_container)
    monkeypatch.setattr(docker, "force_remove_network", remove_network)

    with pytest.raises(RuntimeError, match="cleanup could not be proven"):
        run_credential_free_controlled_dns_probe(
            docker,
            image_content_id="sha256:" + "a" * 64,
        )

    assert len(removed_containers) == 1
    assert removed_containers[0].startswith("aml-dns-forwarder-")
    assert len(removed_networks) == 2
    assert removed_networks[0].startswith("aml-dns-internal-")
    assert removed_networks[1].startswith("aml-dns-egress-")


def _docker_fixture_available() -> bool:
    try:
        with tempfile.TemporaryDirectory(prefix="aml-controlled-dns-fixture-") as directory:
            docker = IsolatedDockerClient(Path(directory))
            daemon = docker.run("version", check=False)
            image = docker.resolve_local_image(PINNED_IMAGE_CONTENT_ID)
    except (FileNotFoundError, RuntimeError, subprocess.TimeoutExpired):
        return False
    return daemon.returncode == 0 and image is not None


@pytest.mark.skipif(
    not _docker_fixture_available(),
    reason="requires a running Docker daemon and pinned provider image",
)
def test_lockdown_synchronously_denies_in_flight_udp_and_tcp(
    tmp_path: Path,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "in-flight-docker-client")
    suffix = uuid.uuid4().hex
    network_name = f"aml-dns-inflight-{suffix}"
    blackhole_name = f"aml-dns-blackhole-{suffix}"
    forwarder_name = f"aml-dns-inflight-forwarder-{suffix}"
    network_id: str | None = None
    blackhole_id: str | None = None
    forwarder_id: str | None = None
    network_attempted = blackhole_attempted = forwarder_attempted = False
    cleanup_results: list[bool] = []
    try:
        network_attempted = True
        network = docker.run(
            "network",
            "create",
            "--label",
            f"{_OWNERSHIP_LABEL_KEY}={network_name}",
            network_name,
        )
        network_id = network.stdout.strip()
        assert len(network_id) == 64

        blackhole_attempted = True
        blackhole_id = docker.create_container(
            "create",
            "--name",
            blackhole_name,
            "--label",
            f"{_OWNERSHIP_LABEL_KEY}={blackhole_name}",
            "--pull",
            "never",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "NET_BIND_SERVICE",
            "--security-opt",
            "no-new-privileges",
            "--network",
            network_name,
            "--user",
            "10001:10001",
            PINNED_IMAGE_CONTENT_ID,
            "node",
            "-e",
            _BLACKHOLE_DNS_SCRIPT,
        )
        docker.run("start", blackhole_id)
        blackhole_ipv4 = docker.run(
            "container",
            "inspect",
            blackhole_name,
            "--format",
            f'{{{{(index .NetworkSettings.Networks "{network_name}").IPAddress}}}}',
        ).stdout.strip()

        forwarder_arguments = list(
            build_controlled_dns_forwarder_container_create_arguments(
                container_name=forwarder_name,
                image_content_id=PINNED_IMAGE_CONTENT_ID,
                egress_network_name=network_name,
            )
        )
        upstream_index = next(
            index
            for index, argument in enumerate(forwarder_arguments)
            if argument.startswith("DNS_UPSTREAM_IPV4=")
        )
        forwarder_arguments[upstream_index] = f"DNS_UPSTREAM_IPV4={blackhole_ipv4}"
        forwarder_attempted = True
        forwarder_id = docker.create_container(*forwarder_arguments)
        docker.run("start", forwarder_id)

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            observed = docker.run(
                *build_controlled_dns_forwarder_control_arguments(
                    forwarder_name=forwarder_name,
                    command="observe",
                ),
                check=False,
                timeout_seconds=8.0,
            )
            if observed.returncode == 0 and not observed.stderr:
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("in-flight DNS forwarder did not become ready")

        result = docker.run(
            "exec",
            forwarder_name,
            "node",
            "-e",
            _IN_FLIGHT_LOCKDOWN_PROBE_SCRIPT,
            check=False,
            timeout_seconds=8.0,
        )
        assert result.returncode == 0
        assert result.stderr == ""
        value = json.loads(result.stdout)
        assert isinstance(value, dict)
        assert set(value) == {
            "active_before_lockdown",
            "locked",
            "udp_denied",
            "tcp_denied",
        }
        assert type(value["active_before_lockdown"]) is int
        assert value["active_before_lockdown"] >= 2
        assert value["udp_denied"] is True
        assert value["tcp_denied"] is True
        locked = parse_controlled_dns_forwarder_evidence(json.dumps(value["locked"]))
        assert locked.active_forward_count == 0
    finally:
        for attempted, container_id, name in (
            (forwarder_attempted, forwarder_id, forwarder_name),
            (blackhole_attempted, blackhole_id, blackhole_name),
        ):
            if not attempted:
                continue
            try:
                removed = docker.force_remove_container(
                    container_id,
                    fallback_identity=ExpectedContainerIdentity(
                        name=name,
                        image_content_id=PINNED_IMAGE_CONTENT_ID,
                        ownership_label_key=_OWNERSHIP_LABEL_KEY,
                        ownership_label_value=name,
                    ),
                )
            except Exception:
                removed = False
            cleanup_results.append(removed)
        if network_attempted:
            try:
                network_removed = docker.force_remove_network(
                    network_id,
                    fallback_identity=ExpectedNetworkIdentity(
                        name=network_name,
                        driver="bridge",
                        internal=False,
                        ownership_label_key=_OWNERSHIP_LABEL_KEY,
                        ownership_label_value=network_name,
                    ),
                )
            except Exception:
                network_removed = False
            cleanup_results.append(network_removed)
        if any(not result for result in cleanup_results):
            raise RuntimeError("in-flight DNS test cleanup could not be proven")


@pytest.mark.skipif(
    not _docker_fixture_available(),
    reason="requires a running Docker daemon and pinned provider image",
)
def test_real_dns_forwarder_closes_embedded_and_direct_bypasses(tmp_path: Path) -> None:
    evidence = run_credential_free_controlled_dns_probe(
        IsolatedDockerClient(tmp_path / "docker-client"),
        image_content_id=PINNED_IMAGE_CONTENT_ID,
    )

    assert evidence.bootstrap_standard_resolution_observed
    assert evidence.bootstrap_embedded_dns_udp_resolution_observed
    assert evidence.bootstrap_forwarder_udp_resolution_observed
    assert evidence.bootstrap_embedded_dns_tcp_resolution_observed
    assert evidence.bootstrap_forwarder_tcp_resolution_observed
    assert evidence.declared_aliases_resolved_to_owned_gateway
    assert evidence.standard_external_resolution_denied_after_lockdown
    assert evidence.embedded_dns_udp_bypass_denied_after_lockdown
    assert evidence.embedded_dns_tcp_bypass_denied_after_lockdown
    assert evidence.forwarder_udp_query_refused_after_lockdown
    assert evidence.forwarder_tcp_query_refused_after_lockdown
    assert evidence.tcp_invalid_frames_rejected
    assert evidence.active_forward_count_zero_at_lockdown
    assert (
        evidence.denied_query_count_after_lockdown
        >= controlled_dns.MINIMUM_CONTROLLED_DNS_DENIAL_QUERY_COUNT
    )
    assert evidence.forwarded_query_count_frozen_after_lockdown
    assert evidence.forwarder_has_only_internal_network
    assert evidence.agent_has_only_internal_network
    assert evidence.agent_removed
    assert evidence.gateway_removed
    assert evidence.forwarder_removed
    assert evidence.networks_removed
