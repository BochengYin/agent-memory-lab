"""A disposable DNS forwarder that becomes deny-only before Agent work."""

from __future__ import annotations

import ipaddress
import json
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from typing import Any

from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
    MINIMUM_CONTROLLED_DNS_DENIAL_QUERY_COUNT,
    ControlledDnsProbeEvidence,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    ExpectedNetworkIdentity,
    IsolatedDockerClient,
)

DNS_FORWARDER_PORT = 53
DNS_CONTROL_PORT = 8053
_UPSTREAM_DNS_IPV4 = "1.1.1.1"
_SUPPORTED_DNS_RECORD_TYPES = ("A", "AAAA")
_OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"
_FEASIBILITY_LABEL = "agent-memory-lab.feasibility=controlled-dns-forwarder"
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_RESOURCE_ID = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class ControlledDnsForwarderEvidence:
    state: str
    transitions: tuple[str, ...]
    forwarded_query_count: int
    denied_query_count: int
    active_forward_count: int


@dataclass(frozen=True)
class ControlledDnsBootstrapEvidence:
    standard_resolution_observed: bool
    embedded_dns_udp_resolution_observed: bool
    forwarder_udp_resolution_observed: bool
    embedded_dns_tcp_resolution_observed: bool
    forwarder_tcp_resolution_observed: bool
    declared_aliases_resolved_to_owned_gateway: bool
    tcp_invalid_frames_rejected: bool


@dataclass(frozen=True)
class ControlledDnsPostLockdownEvidence:
    standard_external_resolution_denied: bool
    embedded_dns_udp_bypass_denied: bool
    embedded_dns_tcp_bypass_denied: bool
    forwarder_udp_query_refused: bool
    forwarder_tcp_query_refused: bool
    final_control: ControlledDnsForwarderEvidence
    forwarded_query_count_frozen: bool


@dataclass(frozen=True)
class ControlledDnsNetworkSetEvidence:
    container_name: str
    network_names: frozenset[str]


@dataclass(frozen=True)
class ControlledDnsContainerCleanupTarget:
    name: str
    container_id: str | None
    image_content_id: str

    def __post_init__(self) -> None:
        _require_name(self.name, label="container cleanup name")
        _require_optional_resource_id(self.container_id, label="container_id")
        _require_image_id(self.image_content_id)


@dataclass(frozen=True)
class ControlledDnsNetworkCleanupTarget:
    name: str
    network_id: str | None
    internal: bool

    def __post_init__(self) -> None:
        _require_name(self.name, label="network cleanup name")
        _require_optional_resource_id(self.network_id, label="network_id")
        if type(self.internal) is not bool:
            raise TypeError("internal must be a bool")


@dataclass(frozen=True)
class ControlledDnsResourceCleanupEvidence:
    name: str
    removed: bool


@dataclass(frozen=True)
class ControlledDnsCleanupEvidence:
    container_removals: tuple[ControlledDnsResourceCleanupEvidence, ...]
    network_removals: tuple[ControlledDnsResourceCleanupEvidence, ...]

    @property
    def all_removed(self) -> bool:
        removals = self.container_removals + self.network_removals
        return bool(removals) and all(removal.removed for removal in removals)


class ControlledDnsRuntime:
    """One staged controlled-DNS runtime without exposing probe scripts or raw JSON."""

    def __init__(
        self,
        docker: IsolatedDockerClient,
        *,
        forwarder_name: str,
        agent_name: str,
        forwarder_ipv4: str,
    ) -> None:
        if type(docker) is not IsolatedDockerClient:
            raise TypeError("docker must be an IsolatedDockerClient")
        _require_name(forwarder_name, label="forwarder_name")
        _require_name(agent_name, label="agent_name")
        self._docker = docker
        self._forwarder_name = forwarder_name
        self._agent_name = agent_name
        self._forwarder_ipv4 = str(_require_private_ipv4(forwarder_ipv4))

    @property
    def forwarder_name(self) -> str:
        return self._forwarder_name

    @property
    def agent_name(self) -> str:
        return self._agent_name

    @property
    def forwarder_ipv4(self) -> str:
        return self._forwarder_ipv4

    def wait_until_ready(self) -> None:
        wait_for_controlled_dns_forwarder_ready(
            self._docker,
            forwarder_name=self._forwarder_name,
        )

    def prove_bootstrap(
        self,
        *,
        owned_gateway_ipv4: str,
        model_alias: str,
        oauth_alias: str,
    ) -> ControlledDnsBootstrapEvidence:
        gateway_ipv4 = str(_require_private_ipv4(owned_gateway_ipv4))
        _require_name(model_alias, label="model_alias")
        _require_name(oauth_alias, label="oauth_alias")
        standard_resolved = _dual_stack_resolution_probe(
            self._docker,
            self._agent_name,
            "example.com",
            expected_resolved=True,
        )
        embedded_udp_resolved = _dual_stack_raw_dns_probe(
            self._docker,
            self._agent_name,
            "127.0.0.11",
            "example.net",
            transport="udp",
            expected="resolved",
        )
        forwarder_udp_resolved = _dual_stack_raw_dns_probe(
            self._docker,
            self._agent_name,
            self._forwarder_ipv4,
            "example.org",
            transport="udp",
            expected="resolved",
        )
        embedded_tcp_resolved = _dual_stack_raw_dns_probe(
            self._docker,
            self._agent_name,
            "127.0.0.11",
            "iana.org",
            transport="tcp",
            expected="resolved",
        )
        forwarder_tcp_resolved = _dual_stack_raw_dns_probe(
            self._docker,
            self._agent_name,
            self._forwarder_ipv4,
            "www.iana.org",
            transport="tcp",
            expected="resolved",
        )
        before_invalid_frames = _run_control(
            self._docker,
            self._forwarder_name,
            "observe",
        )
        invalid_frames_closed = _tcp_framing_guard_probe(
            self._docker,
            self._agent_name,
            self._forwarder_ipv4,
        )
        after_invalid_frames = _run_control(
            self._docker,
            self._forwarder_name,
            "observe",
        )
        unsupported_record_types_rejected = _unsupported_record_type_guard_probe(
            self._docker,
            self._agent_name,
            self._forwarder_ipv4,
        )
        after_unsupported_record_types = _run_control(
            self._docker,
            self._forwarder_name,
            "observe",
        )
        model_lookup = _resolution_probe(
            self._docker,
            self._agent_name,
            model_alias,
            mode="lookup4",
        )
        oauth_lookup = _resolution_probe(
            self._docker,
            self._agent_name,
            oauth_alias,
            mode="lookup4",
        )
        evidence = ControlledDnsBootstrapEvidence(
            standard_resolution_observed=standard_resolved,
            embedded_dns_udp_resolution_observed=embedded_udp_resolved,
            forwarder_udp_resolution_observed=forwarder_udp_resolved,
            embedded_dns_tcp_resolution_observed=embedded_tcp_resolved,
            forwarder_tcp_resolution_observed=forwarder_tcp_resolved,
            declared_aliases_resolved_to_owned_gateway=(
                model_lookup == {"resolved": True, "address": gateway_ipv4}
                and oauth_lookup == {"resolved": True, "address": gateway_ipv4}
            ),
            tcp_invalid_frames_rejected=(
                invalid_frames_closed and after_invalid_frames == before_invalid_frames
            ),
        )
        failed = [
            name
            for name, passed in (
                ("standard", evidence.standard_resolution_observed),
                ("embedded UDP", evidence.embedded_dns_udp_resolution_observed),
                ("forwarder UDP", evidence.forwarder_udp_resolution_observed),
                ("embedded TCP", evidence.embedded_dns_tcp_resolution_observed),
                ("forwarder TCP", evidence.forwarder_tcp_resolution_observed),
                (
                    "declared aliases",
                    evidence.declared_aliases_resolved_to_owned_gateway,
                ),
                ("TCP framing", evidence.tcp_invalid_frames_rejected),
                (
                    "unsupported record types",
                    unsupported_record_types_rejected
                    and after_unsupported_record_types == after_invalid_frames,
                ),
            )
            if not passed
        ]
        if failed:
            raise RuntimeError(f"bootstrap DNS positive control failed: {', '.join(failed)}")
        return evidence

    def lockdown(self) -> ControlledDnsForwarderEvidence:
        evidence = _run_control(self._docker, self._forwarder_name, "lockdown")
        if (
            evidence.state != "LOCKED"
            or evidence.transitions != ("BOOTSTRAP", "LOCKED")
            or evidence.active_forward_count != 0
        ):
            raise RuntimeError("controlled DNS lockdown failed")
        return evidence

    def detach_egress_and_prove_denial(
        self,
        *,
        egress_network_name: str,
        lockdown_ack: ControlledDnsForwarderEvidence,
    ) -> ControlledDnsPostLockdownEvidence:
        _require_name(egress_network_name, label="egress_network_name")
        if (
            type(lockdown_ack) is not ControlledDnsForwarderEvidence
            or lockdown_ack.state != "LOCKED"
            or lockdown_ack.transitions != ("BOOTSTRAP", "LOCKED")
            or lockdown_ack.active_forward_count != 0
        ):
            raise ValueError("lockdown_ack is invalid")
        self._docker.run(
            "network",
            "disconnect",
            egress_network_name,
            self._forwarder_name,
        )
        standard_denied = _dual_stack_resolution_probe(
            self._docker,
            self._agent_name,
            "www.example.com",
            expected_resolved=False,
        )
        embedded_udp_denied = _dual_stack_raw_dns_probe(
            self._docker,
            self._agent_name,
            "127.0.0.11",
            "example.org",
            transport="udp",
            expected="denied",
        )
        embedded_tcp_denied = _dual_stack_raw_dns_probe(
            self._docker,
            self._agent_name,
            "127.0.0.11",
            "www.iana.org",
            transport="tcp",
            expected="denied",
        )
        forwarder_udp_refused = _dual_stack_raw_dns_probe(
            self._docker,
            self._agent_name,
            self._forwarder_ipv4,
            "example.com",
            transport="udp",
            expected="refused",
        )
        forwarder_tcp_refused = _dual_stack_raw_dns_probe(
            self._docker,
            self._agent_name,
            self._forwarder_ipv4,
            "iana.org",
            transport="tcp",
            expected="refused",
        )
        final_control = _run_control(
            self._docker,
            self._forwarder_name,
            "observe",
        )
        evidence = ControlledDnsPostLockdownEvidence(
            standard_external_resolution_denied=standard_denied,
            embedded_dns_udp_bypass_denied=embedded_udp_denied,
            embedded_dns_tcp_bypass_denied=embedded_tcp_denied,
            forwarder_udp_query_refused=forwarder_udp_refused,
            forwarder_tcp_query_refused=forwarder_tcp_refused,
            final_control=final_control,
            forwarded_query_count_frozen=(
                final_control.forwarded_query_count == lockdown_ack.forwarded_query_count
            ),
        )
        if not (
            evidence.standard_external_resolution_denied
            and evidence.embedded_dns_udp_bypass_denied
            and evidence.embedded_dns_tcp_bypass_denied
            and evidence.forwarder_udp_query_refused
            and evidence.forwarder_tcp_query_refused
            and evidence.forwarded_query_count_frozen
            and evidence.final_control.active_forward_count == 0
            and evidence.final_control.denied_query_count
            >= MINIMUM_CONTROLLED_DNS_DENIAL_QUERY_COUNT
        ):
            raise RuntimeError("post-lockdown DNS denial proof failed")
        return evidence

    def inspect_network_set(
        self,
        *,
        container_name: str,
    ) -> ControlledDnsNetworkSetEvidence:
        return ControlledDnsNetworkSetEvidence(
            container_name=container_name,
            network_names=frozenset(_container_network_names(self._docker, container_name)),
        )


_DNS_FORWARDER_SERVER_SCRIPT = r"""
'use strict';
const dgram = require('dgram');
const http = require('http');
const net = require('net');

const dnsPort = Number(process.env.DNS_FORWARDER_PORT);
const controlPort = Number(process.env.DNS_CONTROL_PORT);
const upstreamAddress = process.env.DNS_UPSTREAM_IPV4;
const maximumDnsMessageBytes = 4096;
const upstreamTimeoutMilliseconds = 2500;
const downstreamTimeoutMilliseconds = 4000;
const supportedQuestionTypes = new Map([[1, 4], [28, 16]]);
if (!Number.isInteger(dnsPort) || dnsPort !== 53) process.exit(64);
if (!Number.isInteger(controlPort) || controlPort < 1024) process.exit(64);
if (!/^\d+\.\d+\.\d+\.\d+$/.test(upstreamAddress)) process.exit(64);

let state = 'BOOTSTRAP';
let forwardEpoch = 0;
let udpReady = false;
let tcpReady = false;
const transitions = ['BOOTSTRAP'];
const activeForwards = new Set();
let forwardedQueryCount = 0;
let deniedQueryCount = 0;

function parseQuestion(message, responseExpected) {
  if (
    !Buffer.isBuffer(message) ||
    message.length < 17 ||
    message.length > maximumDnsMessageBytes
  ) return null;
  const flags = message.readUInt16BE(2);
  if (((flags & 0x8000) !== 0) !== responseExpected) return null;
  if ((flags & 0x7800) !== 0 || message.readUInt16BE(4) !== 1) return null;
  let offset = 12;
  let labelCount = 0;
  while (true) {
    if (offset >= message.length) return null;
    const length = message[offset];
    offset += 1;
    if (length === 0) break;
    if (length > 63 || offset + length > message.length) return null;
    labelCount += 1;
    if (labelCount > 127) return null;
    offset += length;
  }
  if (labelCount === 0 || offset + 4 > message.length) return null;
  const questionEnd = offset + 4;
  const questionType = message.readUInt16BE(offset);
  const questionClass = message.readUInt16BE(offset + 2);
  if (!supportedQuestionTypes.has(questionType) || questionClass !== 1) return null;
  return {
    questionEnd,
    questionType,
    questionClass,
    bytes: message.subarray(12, questionEnd),
  };
}

function nameEnd(message, start) {
  let offset = start;
  let labelCount = 0;
  while (true) {
    if (offset >= message.length) return null;
    const length = message[offset];
    if ((length & 0xc0) === 0xc0) {
      if (offset + 1 >= message.length) return null;
      const pointer = ((length & 0x3f) << 8) | message[offset + 1];
      return pointer < message.length ? offset + 2 : null;
    }
    if ((length & 0xc0) !== 0 || length > 63) return null;
    offset += 1;
    if (length === 0) return offset;
    if (offset + length > message.length) return null;
    labelCount += 1;
    if (labelCount > 127) return null;
    offset += length;
  }
}

function hasMatchingAnswer(parsedQuery, response) {
  const answerCount = response.readUInt16BE(6);
  const authorityCount = response.readUInt16BE(8);
  const additionalCount = response.readUInt16BE(10);
  const totalRecordCount = answerCount + authorityCount + additionalCount;
  const expectedDataLength = supportedQuestionTypes.get(parsedQuery.questionType);
  let offset = parsedQuery.questionEnd;
  let matchingAnswerObserved = false;
  for (let record = 0; record < totalRecordCount; record += 1) {
    const resourceRecordStart = nameEnd(response, offset);
    if (resourceRecordStart === null || resourceRecordStart + 10 > response.length) {
      return false;
    }
    const type = response.readUInt16BE(resourceRecordStart);
    const dnsClass = response.readUInt16BE(resourceRecordStart + 2);
    const dataLength = response.readUInt16BE(resourceRecordStart + 8);
    const dataEnd = resourceRecordStart + 10 + dataLength;
    if (dataEnd > response.length) return false;
    if (
      record < answerCount &&
      type === parsedQuery.questionType &&
      dnsClass === parsedQuery.questionClass &&
      dataLength === expectedDataLength
    ) matchingAnswerObserved = true;
    offset = dataEnd;
  }
  return offset === response.length && matchingAnswerObserved;
}

function responseMatchesQuery(query, response) {
  const parsedQuery = parseQuestion(query, false);
  const parsedResponse = parseQuestion(response, true);
  if (parsedQuery === null || parsedResponse === null) return false;
  const responseFlags = response.readUInt16BE(2);
  const responseCode = responseFlags & 0x000f;
  return (
    query.readUInt16BE(0) === response.readUInt16BE(0) &&
    parsedQuery.bytes.equals(parsedResponse.bytes) &&
    (responseFlags & 0x0200) === 0 &&
    (responseCode !== 0 || hasMatchingAnswer(parsedQuery, response))
  );
}

function denialResponse(query) {
  const parsed = parseQuestion(query, false);
  if (parsed === null) return null;
  const response = Buffer.alloc(parsed.questionEnd);
  query.copy(response, 0, 0, parsed.questionEnd);
  const recursionDesired = query.readUInt16BE(2) & 0x0100;
  response.writeUInt16BE(0x8085 | recursionDesired, 2);
  response.writeUInt16BE(1, 4);
  response.writeUInt16BE(0, 6);
  response.writeUInt16BE(0, 8);
  response.writeUInt16BE(0, 10);
  return response;
}

function framed(message) {
  const frame = Buffer.alloc(message.length + 2);
  frame.writeUInt16BE(message.length, 0);
  message.copy(frame, 2);
  return frame;
}

function forwardUdp(query, remote) {
  const upstream = dgram.createSocket('udp4');
  const epoch = forwardEpoch;
  let completed = false;
  let timer;
  const operation = {cancel: () => finish(denialResponse(query), true)};
  const finish = (response, denied) => {
    if (completed) return;
    completed = true;
    if (timer !== undefined) clearTimeout(timer);
    activeForwards.delete(operation);
    upstream.close();
    if (denied) deniedQueryCount += 1;
    if (response !== null) udpServer.send(response, remote.port, remote.address);
  };
  timer = setTimeout(
    () => finish(denialResponse(query), true),
    upstreamTimeoutMilliseconds,
  );
  activeForwards.add(operation);
  upstream.once('message', (response, source) => {
    if (state !== 'BOOTSTRAP' || epoch !== forwardEpoch) {
      finish(denialResponse(query), true);
      return;
    }
    if (
      source.address !== upstreamAddress ||
      source.port !== dnsPort ||
      !responseMatchesQuery(query, response)
    ) return;
    finish(response, false);
  });
  upstream.once('error', () => finish(denialResponse(query), true));
  forwardedQueryCount += 1;
  upstream.send(query, dnsPort, upstreamAddress);
}

const udpServer = dgram.createSocket('udp4');
udpServer.on('listening', () => { udpReady = true; });
udpServer.on('message', (query, remote) => {
  if (parseQuestion(query, false) === null) return;
  if (state === 'LOCKED') {
    deniedQueryCount += 1;
    const response = denialResponse(query);
    if (response !== null) udpServer.send(response, remote.port, remote.address);
    return;
  }
  forwardUdp(query, remote);
});
udpServer.on('error', () => process.exit(70));

function forwardTcp(query, downstream) {
  const upstream = net.connect(dnsPort, upstreamAddress);
  const epoch = forwardEpoch;
  let captured = Buffer.alloc(0);
  let completed = false;
  let timer;
  const operation = {cancel: () => finish(denialResponse(query), true)};
  const finish = (response, denied) => {
    if (completed) return;
    completed = true;
    if (timer !== undefined) clearTimeout(timer);
    activeForwards.delete(operation);
    upstream.destroy();
    if (denied) deniedQueryCount += 1;
    if (response !== null && !downstream.destroyed) downstream.end(framed(response));
    else downstream.destroy();
  };
  timer = setTimeout(
    () => finish(denialResponse(query), true),
    upstreamTimeoutMilliseconds,
  );
  activeForwards.add(operation);
  downstream.once('close', () => finish(null, true));
  upstream.on('connect', () => {
    if (completed) return;
    if (state !== 'BOOTSTRAP' || epoch !== forwardEpoch) {
      finish(denialResponse(query), true);
      return;
    }
    forwardedQueryCount += 1;
    upstream.write(framed(query));
  });
  upstream.on('data', chunk => {
    if (completed) return;
    if (captured.length + chunk.length > maximumDnsMessageBytes + 2) {
      finish(denialResponse(query), true);
      return;
    }
    captured = Buffer.concat([captured, chunk]);
    if (captured.length < 2) return;
    const length = captured.readUInt16BE(0);
    if (length < 12 || length > maximumDnsMessageBytes) {
      finish(denialResponse(query), true);
      return;
    }
    if (captured.length < length + 2) return;
    if (captured.length !== length + 2) {
      finish(denialResponse(query), true);
      return;
    }
    const response = captured.subarray(2);
    if (
      state !== 'BOOTSTRAP' ||
      epoch !== forwardEpoch ||
      !responseMatchesQuery(query, response)
    ) {
      finish(denialResponse(query), true);
      return;
    }
    finish(response, false);
  });
  upstream.once('error', () => finish(denialResponse(query), true));
}

const tcpServer = net.createServer(downstream => {
  let captured = Buffer.alloc(0);
  let handled = false;
  downstream.setTimeout(downstreamTimeoutMilliseconds, () => downstream.destroy());
  downstream.on('data', chunk => {
    if (handled || captured.length + chunk.length > maximumDnsMessageBytes + 2) {
      downstream.destroy();
      return;
    }
    captured = Buffer.concat([captured, chunk]);
    if (captured.length < 2) return;
    const length = captured.readUInt16BE(0);
    if (length < 12 || length > maximumDnsMessageBytes) {
      downstream.destroy();
      return;
    }
    if (captured.length < length + 2) return;
    if (captured.length !== length + 2) {
      downstream.destroy();
      return;
    }
    const query = captured.subarray(2);
    if (parseQuestion(query, false) === null) {
      downstream.destroy();
      return;
    }
    handled = true;
    if (state === 'LOCKED') {
      deniedQueryCount += 1;
      const response = denialResponse(query);
      if (response !== null) downstream.end(framed(response));
      else downstream.destroy();
      return;
    }
    forwardTcp(query, downstream);
  });
  downstream.on('end', () => {
    if (!handled) downstream.destroy();
  });
});
tcpServer.on('listening', () => { tcpReady = true; });
tcpServer.on('error', () => process.exit(70));

function cancelActiveForwards() {
  for (const operation of [...activeForwards]) operation.cancel();
  if (activeForwards.size !== 0) process.exit(70);
}

function controlEvidence() {
  return {
    state,
    transitions: [...transitions],
    forwarded_query_count: forwardedQueryCount,
    denied_query_count: deniedQueryCount,
    active_forward_count: activeForwards.size,
  };
}

const controlServer = http.createServer((request, response) => {
  if (
    request.socket.remoteAddress !== '127.0.0.1' &&
    request.socket.remoteAddress !== '::ffff:127.0.0.1'
  ) {
    response.writeHead(403); response.end(); return;
  }
  const chunks = [];
  let size = 0;
  request.on('data', chunk => {
    size += chunk.length;
    if (size > 1024) request.destroy();
    else chunks.push(chunk);
  });
  request.on('end', () => {
    let payload;
    try { payload = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
    catch (_error) { response.writeHead(400); response.end(); return; }
    if (
      payload === null ||
      typeof payload !== 'object' ||
      Array.isArray(payload) ||
      Object.keys(payload).length !== 1 ||
      typeof payload.command !== 'string'
    ) {
      response.writeHead(400); response.end(); return;
    }
    if (!udpReady || !tcpReady) {
      response.writeHead(503); response.end(); return;
    }
    if (payload.command === 'observe') {
      response.end(JSON.stringify(controlEvidence()));
      return;
    }
    if (payload.command === 'lockdown' && state === 'BOOTSTRAP') {
      state = 'LOCKED';
      forwardEpoch += 1;
      transitions.push('LOCKED');
      cancelActiveForwards();
      response.end(JSON.stringify(controlEvidence()));
      return;
    }
    response.writeHead(409); response.end();
  });
});

udpServer.bind(dnsPort, '0.0.0.0');
tcpServer.listen(dnsPort, '0.0.0.0');
controlServer.listen(controlPort, '127.0.0.1');
""".strip()

_CONTROL_CLIENT_SCRIPT = r"""
'use strict';
const http = require('http');
const payload = process.argv[1];
const request = http.request({
  hostname: '127.0.0.1',
  port: Number(process.env.DNS_CONTROL_PORT),
  method: 'POST',
  path: '/',
  headers: {'content-type': 'application/json', 'content-length': Buffer.byteLength(payload)},
}, response => {
  const chunks = [];
  response.on('data', chunk => chunks.push(chunk));
  response.on('end', () => {
    if (response.statusCode !== 200) process.exit(2);
    process.stdout.write(Buffer.concat(chunks));
  });
});
request.once('error', () => process.exit(3));
request.end(payload);
""".strip()

_RESOLUTION_PROBE_SCRIPT = r"""
'use strict';
const dns = require('dns');
const hostname = process.argv[1];
const mode = process.argv[2];
const finish = value => process.stdout.write(JSON.stringify(value));
if (mode === 'resolve4' || mode === 'resolve6') {
  const resolve = mode === 'resolve4' ? dns.resolve4 : dns.resolve6;
  resolve(hostname, (error, addresses) => finish({
    resolved: !error && Array.isArray(addresses) && addresses.length > 0,
  }));
} else if (mode === 'lookup4') {
  dns.lookup(hostname, {family: 4}, (error, address) => finish({
    resolved: !error,
    address: !error ? address : null,
  }));
} else process.exit(64);
""".strip()

_RAW_DNS_PROBE_SCRIPT = r"""
'use strict';
const crypto = require('crypto');
const dgram = require('dgram');
const net = require('net');

const target = process.argv[1];
const hostname = process.argv[2];
const transport = process.argv[3];
const expected = process.argv[4];
const recordType = process.argv[5];
if (!['udp', 'tcp'].includes(transport)) process.exit(64);
if (!['resolved', 'denied', 'refused'].includes(expected)) process.exit(64);
const recordTypes = new Map([
  ['A', {code: 1, dataLength: 4}],
  ['AAAA', {code: 28, dataLength: 16}],
]);
if (!recordTypes.has(recordType)) process.exit(64);
const record = recordTypes.get(recordType);

const labels = hostname.split('.');
if (
  labels.length < 2 ||
  labels.some(label => !/^[A-Za-z0-9-]{1,63}$/.test(label))
) process.exit(64);
const parts = [];
for (const label of labels) {
  parts.push(Buffer.from([label.length]), Buffer.from(label, 'ascii'));
}
const questionTrailer = Buffer.alloc(5);
questionTrailer.writeUInt8(0, 0);
questionTrailer.writeUInt16BE(record.code, 1);
questionTrailer.writeUInt16BE(1, 3);
parts.push(questionTrailer);
const question = Buffer.concat(parts);
const query = Buffer.alloc(12 + question.length);
const transactionId = crypto.randomBytes(2).readUInt16BE(0);
query.writeUInt16BE(transactionId, 0);
query.writeUInt16BE(0x0100, 2);
query.writeUInt16BE(1, 4);
question.copy(query, 12);

function responseMatches(response) {
  if (!Buffer.isBuffer(response) || response.length < query.length) return false;
  const flags = response.readUInt16BE(2);
  if (response.readUInt16BE(0) !== transactionId) return false;
  if ((flags & 0x8000) === 0 || (flags & 0x7800) !== 0) return false;
  if (response.readUInt16BE(4) !== 1) return false;
  if (!response.subarray(12, query.length).equals(question)) return false;
  const responseCode = flags & 0x000f;
  if (expected === 'resolved') {
    return responseCode === 0 && hasExpectedAnswer(response);
  }
  return (
    (responseCode === 5 || (expected === 'denied' && responseCode === 2)) &&
    response.length === query.length &&
    response.readUInt16BE(6) === 0 &&
    response.readUInt16BE(8) === 0 &&
    response.readUInt16BE(10) === 0
  );
}

function nameEnd(message, start) {
  let offset = start;
  let labelCount = 0;
  while (true) {
    if (offset >= message.length) return null;
    const length = message[offset];
    if ((length & 0xc0) === 0xc0) {
      if (offset + 1 >= message.length) return null;
      const pointer = ((length & 0x3f) << 8) | message[offset + 1];
      return pointer < message.length ? offset + 2 : null;
    }
    if ((length & 0xc0) !== 0 || length > 63) return null;
    offset += 1;
    if (length === 0) return offset;
    if (offset + length > message.length) return null;
    labelCount += 1;
    if (labelCount > 127) return null;
    offset += length;
  }
}

function hasExpectedAnswer(response) {
  const answerCount = response.readUInt16BE(6);
  const authorityCount = response.readUInt16BE(8);
  const additionalCount = response.readUInt16BE(10);
  const totalRecordCount = answerCount + authorityCount + additionalCount;
  let offset = query.length;
  let expectedAnswerObserved = false;
  for (let resourceRecord = 0; resourceRecord < totalRecordCount; resourceRecord += 1) {
    const resourceRecordStart = nameEnd(response, offset);
    if (resourceRecordStart === null || resourceRecordStart + 10 > response.length) {
      return false;
    }
    const type = response.readUInt16BE(resourceRecordStart);
    const dnsClass = response.readUInt16BE(resourceRecordStart + 2);
    const dataLength = response.readUInt16BE(resourceRecordStart + 8);
    const dataEnd = resourceRecordStart + 10 + dataLength;
    if (dataEnd > response.length) return false;
    if (
      resourceRecord < answerCount &&
      type === record.code &&
      dnsClass === 1 &&
      dataLength === record.dataLength
    ) {
      expectedAnswerObserved = true;
    }
    offset = dataEnd;
  }
  return offset === response.length && expectedAnswerObserved;
}

let completed = false;
let timer;
let socket;
function finish(matched) {
  if (completed) return;
  completed = true;
  if (timer !== undefined) clearTimeout(timer);
  if (socket !== undefined) {
    if (transport === 'udp') socket.close();
    else socket.destroy();
  }
  process.stdout.write(JSON.stringify({matched}));
}

timer = setTimeout(() => finish(false), 5000);
if (transport === 'udp') {
  socket = dgram.createSocket('udp4');
  socket.once('message', (response, remote) => finish(
    remote.address === target &&
    remote.port === 53 &&
    responseMatches(response)
  ));
  socket.once('error', () => finish(false));
  socket.send(query, 53, target);
} else {
  socket = net.connect(53, target);
  let captured = Buffer.alloc(0);
  socket.once('connect', () => {
    const frame = Buffer.alloc(query.length + 2);
    frame.writeUInt16BE(query.length, 0);
    query.copy(frame, 2);
    if (target === '127.0.0.11') {
      socket.write(frame);
      return;
    }
    socket.write(frame.subarray(0, 1));
    setTimeout(() => {
      if (completed) return;
      socket.write(frame.subarray(1));
    }, 10);
  });
  socket.on('data', chunk => {
    if (captured.length + chunk.length > 4098) {
      finish(false);
      return;
    }
    captured = Buffer.concat([captured, chunk]);
    if (captured.length < 2) return;
    const length = captured.readUInt16BE(0);
    if (length < 12 || length > 4096) {
      finish(false);
      return;
    }
    if (captured.length < length + 2) return;
    if (captured.length !== length + 2) {
      finish(false);
      return;
    }
    finish(
      socket.remoteAddress === target &&
      socket.remotePort === 53 &&
      responseMatches(captured.subarray(2))
    );
  });
  socket.once('error', () => finish(false));
  socket.once('close', () => finish(false));
}
""".strip()


_TCP_FRAMING_GUARD_PROBE_SCRIPT = r"""
'use strict';
const net = require('net');
const target = process.argv[1];

const question = Buffer.from([
  7, 101, 120, 97, 109, 112, 108, 101,
  3, 99, 111, 109, 0, 0, 1, 0, 1,
]);
const query = Buffer.alloc(12 + question.length);
query.writeUInt16BE(0x414d, 0);
query.writeUInt16BE(0x0100, 2);
query.writeUInt16BE(1, 4);
question.copy(query, 12);
const frame = Buffer.alloc(query.length + 2);
frame.writeUInt16BE(query.length, 0);
query.copy(frame, 2);

function expectClosed(kind) {
  return new Promise(resolve => {
    const socket = net.connect(53, target);
    let connected = false;
    let completed = false;
    const timer = setTimeout(() => finish(false), 6000);
    const finish = rejected => {
      if (completed) return;
      completed = true;
      clearTimeout(timer);
      socket.destroy();
      resolve(rejected);
    };
    socket.once('connect', () => {
      connected = true;
      if (kind === 'oversized') {
        const header = Buffer.alloc(2);
        header.writeUInt16BE(4097, 0);
        socket.end(header);
      } else if (kind === 'incomplete') {
        socket.write(frame.subarray(0, 2));
      } else if (kind === 'multiple') {
        socket.end(Buffer.concat([frame, frame]));
      } else process.exit(64);
    });
    socket.once('data', () => finish(false));
    socket.once('error', () => finish(connected));
    socket.once('close', () => finish(connected));
  });
}

(async () => {
  const oversizedRejected = await expectClosed('oversized');
  const incompleteRejected = await expectClosed('incomplete');
  const multipleRejected = await expectClosed('multiple');
  process.stdout.write(JSON.stringify({
    oversized_rejected: oversizedRejected,
    incomplete_rejected: incompleteRejected,
    multiple_rejected: multipleRejected,
  }));
})().catch(() => process.exit(1));
""".strip()


_UNSUPPORTED_RECORD_TYPE_GUARD_PROBE_SCRIPT = r"""
'use strict';
const dgram = require('dgram');
const net = require('net');
const target = process.argv[1];

function query(transactionId, recordType) {
  const question = Buffer.from([
    7, 101, 120, 97, 109, 112, 108, 101,
    3, 99, 111, 109, 0, 0, 0, 0, 1,
  ]);
  question.writeUInt16BE(recordType, question.length - 4);
  const message = Buffer.alloc(12 + question.length);
  message.writeUInt16BE(transactionId, 0);
  message.writeUInt16BE(0x0100, 2);
  message.writeUInt16BE(1, 4);
  question.copy(message, 12);
  return message;
}

function udpRejected() {
  return new Promise(resolve => {
    const socket = dgram.createSocket('udp4');
    let completed = false;
    const timer = setTimeout(() => finish(true), 300);
    const finish = rejected => {
      if (completed) return;
      completed = true;
      clearTimeout(timer);
      socket.close();
      resolve(rejected);
    };
    socket.once('message', () => finish(false));
    socket.once('error', () => finish(false));
    socket.send(query(0x4d58, 15), 53, target);
  });
}

function tcpRejected() {
  return new Promise(resolve => {
    const socket = net.connect(53, target);
    let completed = false;
    let connected = false;
    const timer = setTimeout(() => finish(false), 1000);
    const finish = rejected => {
      if (completed) return;
      completed = true;
      clearTimeout(timer);
      socket.destroy();
      resolve(rejected);
    };
    socket.once('connect', () => {
      connected = true;
      const message = query(0x414e, 255);
      const frame = Buffer.alloc(message.length + 2);
      frame.writeUInt16BE(message.length, 0);
      message.copy(frame, 2);
      socket.end(frame);
    });
    socket.once('data', () => finish(false));
    socket.once('error', () => finish(connected));
    socket.once('close', () => finish(connected));
  });
}

(async () => {
  const [udp, tcp] = await Promise.all([udpRejected(), tcpRejected()]);
  process.stdout.write(JSON.stringify({udp_rejected: udp, tcp_rejected: tcp}));
})().catch(() => process.exit(1));
""".strip()


def build_controlled_dns_forwarder_container_create_arguments(
    *,
    container_name: str,
    image_content_id: str,
    egress_network_name: str,
) -> tuple[str, ...]:
    _require_name(container_name, label="container_name")
    _require_name(egress_network_name, label="egress_network_name")
    _require_image_id(image_content_id)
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
        "--cap-drop",
        "ALL",
        "--cap-add",
        "NET_BIND_SERVICE",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "64",
        "--memory",
        "128m",
        "--cpus",
        "0.5",
        "--log-driver",
        "none",
        "--network",
        egress_network_name,
        "--user",
        "10001:10001",
        "--env",
        f"DNS_FORWARDER_PORT={DNS_FORWARDER_PORT}",
        "--env",
        f"DNS_CONTROL_PORT={DNS_CONTROL_PORT}",
        "--env",
        f"DNS_UPSTREAM_IPV4={_UPSTREAM_DNS_IPV4}",
        image_content_id,
        "node",
        "-e",
        _DNS_FORWARDER_SERVER_SCRIPT,
    )


def build_controlled_dns_forwarder_internal_connect_arguments(
    *,
    internal_network_name: str,
    forwarder_name: str,
    forwarder_alias: str,
) -> tuple[str, ...]:
    for value, label in (
        (internal_network_name, "internal_network_name"),
        (forwarder_name, "forwarder_name"),
        (forwarder_alias, "forwarder_alias"),
    ):
        _require_name(value, label=label)
    return (
        "network",
        "connect",
        "--alias",
        forwarder_alias,
        internal_network_name,
        forwarder_name,
    )


def build_agent_controlled_dns_arguments(forwarder_ipv4: str) -> tuple[str, ...]:
    address = _require_private_ipv4(forwarder_ipv4)
    return (
        "--dns",
        str(address),
        "--dns-option",
        "timeout:1",
        "--dns-option",
        "attempts:1",
    )


def build_controlled_dns_forwarder_control_arguments(
    *,
    forwarder_name: str,
    command: str,
) -> tuple[str, ...]:
    _require_name(forwarder_name, label="forwarder_name")
    if command not in {"observe", "lockdown"}:
        raise ValueError("DNS control command is unsupported")
    payload = json.dumps({"command": command}, separators=(",", ":"), sort_keys=True)
    return (
        "exec",
        forwarder_name,
        "node",
        "-e",
        _CONTROL_CLIENT_SCRIPT,
        payload,
    )


def parse_controlled_dns_forwarder_evidence(
    output: str,
) -> ControlledDnsForwarderEvidence:
    evidence = _parse_control_evidence(output)
    if (
        evidence.state != "LOCKED"
        or evidence.transitions != ("BOOTSTRAP", "LOCKED")
        or evidence.active_forward_count != 0
    ):
        raise ValueError("DNS control evidence is invalid")
    return evidence


def wait_for_controlled_dns_forwarder_ready(
    docker: IsolatedDockerClient,
    *,
    forwarder_name: str,
) -> None:
    if type(docker) is not IsolatedDockerClient:
        raise TypeError("docker must be an IsolatedDockerClient")
    _require_name(forwarder_name, label="forwarder_name")
    _wait_until_ready(docker, forwarder_name)


def read_controlled_dns_container_internal_ipv4(
    docker: IsolatedDockerClient,
    *,
    container_name: str,
    internal_network_name: str,
) -> str:
    if type(docker) is not IsolatedDockerClient:
        raise TypeError("docker must be an IsolatedDockerClient")
    return _container_network_ipv4(
        docker,
        container_name,
        internal_network_name,
    )


def cleanup_controlled_dns_resources(
    docker: IsolatedDockerClient,
    *,
    containers: tuple[ControlledDnsContainerCleanupTarget, ...] = (),
    networks: tuple[ControlledDnsNetworkCleanupTarget, ...] = (),
) -> ControlledDnsCleanupEvidence:
    """Attempt every listed removal, then fail if any absence proof is missing."""

    if type(docker) is not IsolatedDockerClient:
        raise TypeError("docker must be an IsolatedDockerClient")
    if type(containers) is not tuple or any(
        type(target) is not ControlledDnsContainerCleanupTarget for target in containers
    ):
        raise TypeError("containers must be typed cleanup targets")
    if type(networks) is not tuple or any(
        type(target) is not ControlledDnsNetworkCleanupTarget for target in networks
    ):
        raise TypeError("networks must be typed cleanup targets")
    names = [target.name for target in containers] + [target.name for target in networks]
    if len(names) != len(set(names)):
        raise ValueError("cleanup target names must be unique")
    container_removals = tuple(
        ControlledDnsResourceCleanupEvidence(
            name=target.name,
            removed=_remove_container(
                docker,
                target.container_id,
                target.name,
                target.image_content_id,
            ),
        )
        for target in containers
    )
    network_removals = tuple(
        ControlledDnsResourceCleanupEvidence(
            name=target.name,
            removed=_remove_network(
                docker,
                target.network_id,
                target.name,
                internal=target.internal,
            ),
        )
        for target in networks
    )
    evidence = ControlledDnsCleanupEvidence(
        container_removals=container_removals,
        network_removals=network_removals,
    )
    if not evidence.all_removed:
        raise RuntimeError("controlled DNS cleanup could not be proven")
    return evidence


def run_credential_free_controlled_dns_probe(
    docker: IsolatedDockerClient,
    *,
    image_content_id: str,
) -> ControlledDnsProbeEvidence:
    """Prove custom DNS closes both libc and raw embedded-DNS bypasses."""

    if type(docker) is not IsolatedDockerClient:
        raise TypeError("docker must be an IsolatedDockerClient")
    _require_image_id(image_content_id)
    suffix = uuid.uuid4().hex
    internal_network = f"aml-dns-internal-{suffix}"
    egress_network = f"aml-dns-egress-{suffix}"
    forwarder_name = f"aml-dns-forwarder-{suffix}"
    gateway_name = f"aml-dns-gateway-{suffix}"
    agent_name = f"aml-dns-agent-{suffix}"
    network_ids: dict[str, str | None] = {}
    container_ids: dict[str, str | None] = {}
    agent_removed = gateway_removed = forwarder_removed = networks_removed = False
    try:
        for name, internal in ((internal_network, True), (egress_network, False)):
            network_ids[name] = None
            network_ids[name] = _create_network(docker, name, internal=internal)
        container_ids[forwarder_name] = None
        container_ids[forwarder_name] = docker.create_container(
            *build_controlled_dns_forwarder_container_create_arguments(
                container_name=forwarder_name,
                image_content_id=image_content_id,
                egress_network_name=egress_network,
            )
        )
        docker.run(
            *build_controlled_dns_forwarder_internal_connect_arguments(
                internal_network_name=internal_network,
                forwarder_name=forwarder_name,
                forwarder_alias="controlled-dns",
            )
        )
        container_ids[gateway_name] = None
        container_ids[gateway_name] = docker.create_container(
            *_placeholder_gateway_arguments(
                container_name=gateway_name,
                image_content_id=image_content_id,
                internal_network_name=internal_network,
            )
        )
        for name in (forwarder_name, gateway_name):
            container_id = container_ids[name]
            assert container_id is not None
            docker.run("start", container_id)
        wait_for_controlled_dns_forwarder_ready(
            docker,
            forwarder_name=forwarder_name,
        )
        forwarder_ipv4 = read_controlled_dns_container_internal_ipv4(
            docker,
            container_name=forwarder_name,
            internal_network_name=internal_network,
        )
        gateway_ipv4 = read_controlled_dns_container_internal_ipv4(
            docker,
            container_name=gateway_name,
            internal_network_name=internal_network,
        )
        container_ids[agent_name] = None
        container_ids[agent_name] = docker.create_container(
            *_probe_agent_arguments(
                container_name=agent_name,
                image_content_id=image_content_id,
                internal_network_name=internal_network,
                forwarder_ipv4=forwarder_ipv4,
            )
        )
        assert container_ids[agent_name] is not None
        docker.run("start", container_ids[agent_name])
        runtime = ControlledDnsRuntime(
            docker,
            forwarder_name=forwarder_name,
            agent_name=agent_name,
            forwarder_ipv4=forwarder_ipv4,
        )
        bootstrap = runtime.prove_bootstrap(
            owned_gateway_ipv4=gateway_ipv4,
            model_alias="model-gateway",
            oauth_alias="oauth-gateway",
        )
        locked = runtime.lockdown()
        post_lockdown = runtime.detach_egress_and_prove_denial(
            egress_network_name=egress_network,
            lockdown_ack=locked,
        )
        forwarder_internal_only = runtime.inspect_network_set(
            container_name=forwarder_name
        ).network_names == frozenset({internal_network})
        agent_internal_only = runtime.inspect_network_set(
            container_name=agent_name
        ).network_names == frozenset({internal_network})
    finally:
        cleanup = cleanup_controlled_dns_resources(
            docker,
            containers=tuple(
                ControlledDnsContainerCleanupTarget(
                    name=name,
                    container_id=container_ids[name],
                    image_content_id=image_content_id,
                )
                for name in (agent_name, gateway_name, forwarder_name)
                if name in container_ids
            ),
            networks=tuple(
                ControlledDnsNetworkCleanupTarget(
                    name=name,
                    network_id=network_ids[name],
                    internal=name == internal_network,
                )
                for name in (internal_network, egress_network)
                if name in network_ids
            ),
        )
        removed = {
            evidence.name: evidence.removed
            for evidence in cleanup.container_removals + cleanup.network_removals
        }
        agent_removed = removed.get(agent_name, False)
        gateway_removed = removed.get(gateway_name, False)
        forwarder_removed = removed.get(forwarder_name, False)
        networks_removed = all(
            removed.get(name, False) for name in (internal_network, egress_network)
        )
    return ControlledDnsProbeEvidence(
        bootstrap_standard_resolution_observed=(bootstrap.standard_resolution_observed),
        bootstrap_embedded_dns_udp_resolution_observed=(
            bootstrap.embedded_dns_udp_resolution_observed
        ),
        bootstrap_forwarder_udp_resolution_observed=(bootstrap.forwarder_udp_resolution_observed),
        bootstrap_embedded_dns_tcp_resolution_observed=(
            bootstrap.embedded_dns_tcp_resolution_observed
        ),
        bootstrap_forwarder_tcp_resolution_observed=(bootstrap.forwarder_tcp_resolution_observed),
        declared_aliases_resolved_to_owned_gateway=(
            bootstrap.declared_aliases_resolved_to_owned_gateway
        ),
        standard_external_resolution_denied_after_lockdown=(
            post_lockdown.standard_external_resolution_denied
        ),
        embedded_dns_udp_bypass_denied_after_lockdown=(
            post_lockdown.embedded_dns_udp_bypass_denied
        ),
        embedded_dns_tcp_bypass_denied_after_lockdown=(
            post_lockdown.embedded_dns_tcp_bypass_denied
        ),
        forwarder_udp_query_refused_after_lockdown=(post_lockdown.forwarder_udp_query_refused),
        forwarder_tcp_query_refused_after_lockdown=(post_lockdown.forwarder_tcp_query_refused),
        tcp_invalid_frames_rejected=bootstrap.tcp_invalid_frames_rejected,
        active_forward_count_zero_at_lockdown=(locked.active_forward_count == 0),
        denied_query_count_after_lockdown=(post_lockdown.final_control.denied_query_count),
        forwarded_query_count_frozen_after_lockdown=(post_lockdown.forwarded_query_count_frozen),
        forwarder_has_only_internal_network=forwarder_internal_only,
        agent_has_only_internal_network=agent_internal_only,
        agent_removed=agent_removed,
        gateway_removed=gateway_removed,
        forwarder_removed=forwarder_removed,
        networks_removed=networks_removed,
    )


def _parse_control_evidence(output: str) -> ControlledDnsForwarderEvidence:
    try:
        value = json.loads(output)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("DNS control evidence is invalid") from None
    if not isinstance(value, dict) or set(value) != {
        "state",
        "transitions",
        "forwarded_query_count",
        "denied_query_count",
        "active_forward_count",
    }:
        raise ValueError("DNS control evidence is invalid")
    state = value["state"]
    transitions = value["transitions"]
    counts = (
        value["forwarded_query_count"],
        value["denied_query_count"],
        value["active_forward_count"],
    )
    if (
        state not in {"BOOTSTRAP", "LOCKED"}
        or type(transitions) is not list
        or transitions != (["BOOTSTRAP"] if state == "BOOTSTRAP" else ["BOOTSTRAP", "LOCKED"])
        or any(type(count) is not int or count < 0 for count in counts)
    ):
        raise ValueError("DNS control evidence is invalid")
    return ControlledDnsForwarderEvidence(
        state=state,
        transitions=tuple(transitions),
        forwarded_query_count=counts[0],
        denied_query_count=counts[1],
        active_forward_count=counts[2],
    )


def _run_control(
    docker: IsolatedDockerClient,
    forwarder_name: str,
    command: str,
) -> ControlledDnsForwarderEvidence:
    result = docker.run(
        *build_controlled_dns_forwarder_control_arguments(
            forwarder_name=forwarder_name,
            command=command,
        ),
        check=False,
        timeout_seconds=8.0,
    )
    if result.returncode != 0 or result.stderr:
        raise RuntimeError("controlled DNS command failed")
    return _parse_control_evidence(result.stdout)


def _wait_until_ready(docker: IsolatedDockerClient, forwarder_name: str) -> None:
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        try:
            if _run_control(docker, forwarder_name, "observe").state == "BOOTSTRAP":
                return
        except (RuntimeError, ValueError, subprocess.SubprocessError):
            pass
        time.sleep(0.05)
    raise RuntimeError("controlled DNS forwarder did not become ready")


def _resolution_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    hostname: str,
    *,
    mode: str,
) -> dict[str, Any]:
    if mode not in {"resolve4", "resolve6", "lookup4"}:
        raise ValueError("DNS probe mode is invalid")
    result = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _RESOLUTION_PROBE_SCRIPT,
        hostname,
        mode,
        check=False,
        timeout_seconds=8.0,
    )
    if result.returncode != 0 or result.stderr:
        raise RuntimeError("DNS resolution probe failed")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("DNS resolution probe returned invalid evidence") from None
    expected = {"resolved"} if mode != "lookup4" else {"resolved", "address"}
    if (
        not isinstance(value, dict)
        or set(value) != expected
        or type(value["resolved"]) is not bool
        or (
            mode == "lookup4"
            and value["address"] is not None
            and not isinstance(value["address"], str)
        )
    ):
        raise RuntimeError("DNS resolution probe returned invalid evidence")
    return value


def _dual_stack_resolution_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    hostname: str,
    *,
    expected_resolved: bool,
) -> bool:
    if type(expected_resolved) is not bool:
        raise TypeError("expected_resolved must be a bool")
    results = tuple(
        _resolution_probe(
            docker,
            agent_name,
            hostname,
            mode=mode,
        )["resolved"]
        for mode in ("resolve4", "resolve6")
    )
    return all(result is expected_resolved for result in results)


def _raw_dns_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    target: str,
    hostname: str,
    *,
    transport: str,
    expected: str,
    record_type: str,
) -> bool:
    if transport not in {"udp", "tcp"} or expected not in {
        "resolved",
        "denied",
        "refused",
    }:
        raise ValueError("raw DNS probe contract is invalid")
    if record_type not in _SUPPORTED_DNS_RECORD_TYPES:
        raise ValueError("raw DNS probe record type is invalid")
    result = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _RAW_DNS_PROBE_SCRIPT,
        target,
        hostname,
        transport,
        expected,
        record_type,
        check=False,
        timeout_seconds=8.0,
    )
    if result.returncode != 0 or result.stderr:
        raise RuntimeError("raw DNS probe failed")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("raw DNS probe returned invalid evidence") from None
    if (
        not isinstance(value, dict)
        or set(value) != {"matched"}
        or type(value["matched"]) is not bool
    ):
        raise RuntimeError("raw DNS probe returned invalid evidence")
    return value["matched"]


def _dual_stack_raw_dns_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    target: str,
    hostname: str,
    *,
    transport: str,
    expected: str,
) -> bool:
    results = tuple(
        _raw_dns_probe(
            docker,
            agent_name,
            target,
            hostname,
            transport=transport,
            expected=expected,
            record_type=record_type,
        )
        for record_type in _SUPPORTED_DNS_RECORD_TYPES
    )
    return all(results)


def _tcp_framing_guard_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    target: str,
) -> bool:
    result = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _TCP_FRAMING_GUARD_PROBE_SCRIPT,
        target,
        check=False,
        timeout_seconds=20.0,
    )
    if result.returncode != 0 or result.stderr:
        raise RuntimeError("TCP framing guard probe failed")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("TCP framing guard probe returned invalid evidence") from None
    expected_keys = {
        "oversized_rejected",
        "incomplete_rejected",
        "multiple_rejected",
    }
    if (
        not isinstance(value, dict)
        or set(value) != expected_keys
        or any(type(value[key]) is not bool for key in expected_keys)
    ):
        raise RuntimeError("TCP framing guard probe returned invalid evidence")
    return all(value[key] for key in expected_keys)


def _unsupported_record_type_guard_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    target: str,
) -> bool:
    result = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _UNSUPPORTED_RECORD_TYPE_GUARD_PROBE_SCRIPT,
        target,
        check=False,
        timeout_seconds=4.0,
    )
    if result.returncode != 0 or result.stderr:
        raise RuntimeError("unsupported DNS record type guard probe failed")
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(
            "unsupported DNS record type guard probe returned invalid evidence"
        ) from None
    expected_keys = {"udp_rejected", "tcp_rejected"}
    if (
        not isinstance(value, dict)
        or set(value) != expected_keys
        or any(type(value[key]) is not bool for key in expected_keys)
    ):
        raise RuntimeError("unsupported DNS record type guard probe returned invalid evidence")
    return all(value[key] for key in expected_keys)


def _container_network_ipv4(
    docker: IsolatedDockerClient,
    container_name: str,
    network_name: str,
) -> str:
    _require_name(container_name, label="container_name")
    _require_name(network_name, label="network_name")
    result = docker.run(
        "container",
        "inspect",
        container_name,
        "--format",
        f'{{{{(index .NetworkSettings.Networks "{network_name}").IPAddress}}}}',
    )
    return str(_require_private_ipv4(result.stdout.strip()))


def _container_network_names(
    docker: IsolatedDockerClient,
    container_name: str,
) -> set[str]:
    result = docker.run(
        "container",
        "inspect",
        container_name,
        "--format",
        "{{json .NetworkSettings.Networks}}",
    )
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("container network inspection failed") from None
    if not isinstance(value, dict) or any(not isinstance(name, str) for name in value):
        raise RuntimeError("container network inspection failed")
    return set(value)


def _create_network(docker: IsolatedDockerClient, name: str, *, internal: bool) -> str:
    result = docker.run(
        "network",
        "create",
        "--label",
        f"{_OWNERSHIP_LABEL_KEY}={name}",
        *(("--internal",) if internal else ()),
        name,
    )
    network_id = result.stdout.strip()
    if len(network_id) != 64 or any(
        character not in "0123456789abcdef" for character in network_id
    ):
        raise RuntimeError("network creation returned an invalid identity")
    return network_id


def _placeholder_gateway_arguments(
    *,
    container_name: str,
    image_content_id: str,
    internal_network_name: str,
) -> tuple[str, ...]:
    return (
        "create",
        "--name",
        container_name,
        "--label",
        f"{_OWNERSHIP_LABEL_KEY}={container_name}",
        "--pull",
        "never",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--network",
        internal_network_name,
        "--network-alias",
        "model-gateway",
        "--network-alias",
        "oauth-gateway",
        image_content_id,
        "sleep",
        "120",
    )


def _probe_agent_arguments(
    *,
    container_name: str,
    image_content_id: str,
    internal_network_name: str,
    forwarder_ipv4: str,
) -> tuple[str, ...]:
    return (
        "create",
        "--name",
        container_name,
        "--label",
        f"{_OWNERSHIP_LABEL_KEY}={container_name}",
        "--pull",
        "never",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--network",
        internal_network_name,
        *build_agent_controlled_dns_arguments(forwarder_ipv4),
        "--user",
        "10001:10001",
        image_content_id,
        "sleep",
        "120",
    )


def _remove_container(
    docker: IsolatedDockerClient,
    container_id: str | None,
    name: str,
    image_content_id: str,
) -> bool:
    try:
        return docker.force_remove_container(
            container_id,
            fallback_identity=ExpectedContainerIdentity(
                name=name,
                image_content_id=image_content_id,
                ownership_label_key=_OWNERSHIP_LABEL_KEY,
                ownership_label_value=name,
            ),
        )
    except Exception:
        return False


def _remove_network(
    docker: IsolatedDockerClient,
    network_id: str | None,
    name: str,
    *,
    internal: bool,
) -> bool:
    try:
        return docker.force_remove_network(
            network_id,
            fallback_identity=ExpectedNetworkIdentity(
                name=name,
                driver="bridge",
                internal=internal,
                ownership_label_key=_OWNERSHIP_LABEL_KEY,
                ownership_label_value=name,
            ),
        )
    except Exception:
        return False


def _require_name(value: str, *, label: str) -> None:
    if type(value) is not str or _SAFE_NAME.fullmatch(value) is None:
        raise ValueError(f"{label} is unsafe")


def _require_image_id(value: str) -> None:
    if type(value) is not str or _IMAGE_ID.fullmatch(value) is None:
        raise ValueError("image_content_id must be an immutable sha256 identity")


def _require_optional_resource_id(value: str | None, *, label: str) -> None:
    if value is not None and (type(value) is not str or _RESOURCE_ID.fullmatch(value) is None):
        raise ValueError(f"{label} must be a 64-character lowercase hex identity")


def _require_private_ipv4(value: str) -> ipaddress.IPv4Address:
    if type(value) is not str:
        raise ValueError("DNS forwarder must have a private IPv4 address")
    try:
        address = ipaddress.IPv4Address(value)
    except ipaddress.AddressValueError:
        raise ValueError("DNS forwarder must have a private IPv4 address") from None
    if (
        not address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or address.is_reserved
    ):
        raise ValueError("DNS forwarder must have a private IPv4 address")
    return address
