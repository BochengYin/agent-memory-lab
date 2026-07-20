"""Credential-free atomic model/OAuth gateway feasibility substrate.

The module deliberately exposes only Docker argument builders, the shared
control-plane arguments, a strict terminal-evidence splitter, and one disposable
real-Docker probe.  The shared gateway implementation, SSE parser, lifecycle,
and cleanup protocol stay behind that small interface.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
    ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION as ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
    GATEWAY_ATTEMPT_SCHEMA_VERSION as GATEWAY_ATTEMPT_SCHEMA_VERSION,
    AtomicGatewayAttemptEvidence,
    AtomicGatewayAttemptPairEvidence,
    AtomicGatewayKind as AtomicGatewayKind,
    parse_atomic_gateway_attempt_pair_payload,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    ExpectedNetworkIdentity,
    IsolatedDockerClient,
)

MODEL_GATEWAY_PORT = 8080
OAUTH_GATEWAY_PORT = 8082
CONTROL_PORT = 8090
USAGE_SOURCE_PORT = 8081
CREDENTIAL_FREE_AGENT_PHASE_TIMEOUT_SECONDS = 30
MAXIMUM_AGENT_PHASE_TIMEOUT_SECONDS = 7200

_OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"
_FEASIBILITY_LABEL = "agent-memory-lab.feasibility=atomic-declared-gateway"
_SAFE_DOCKER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_IMAGE_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_ATTEMPT_IDS = frozenset({"attempt-1", "attempt-2"})
_CONTROL_COMMANDS = frozenset({"activate", "observe", "begin_revoke", "seal"})


@dataclass(frozen=True)
class AtomicGatewaySubstrateEvidence:
    attempt_ids: tuple[str, str]
    attempt_pairs: tuple[
        AtomicGatewayAttemptPairEvidence,
        AtomicGatewayAttemptPairEvidence,
    ]
    one_shared_gateway_deployment: bool
    atomic_revoke_proven_for_attempts: tuple[bool, bool]
    model_wrong_path_denied_for_attempts: tuple[bool, bool]
    model_wrong_method_denied_for_attempts: tuple[bool, bool]
    oauth_wrong_authority_denied_for_attempts: tuple[bool, bool]
    model_attempts: tuple[AtomicGatewayAttemptEvidence, AtomicGatewayAttemptEvidence]
    oauth_attempts: tuple[AtomicGatewayAttemptEvidence, AtomicGatewayAttemptEvidence]
    direct_model_route_denied: bool
    direct_oauth_route_denied: bool
    general_network_denied: bool
    gateway_removed: bool
    usage_source_removed: bool
    agent_removed: bool
    networks_removed: bool
    slow_downstream_seal_blocked_for_attempts: tuple[bool, bool] = (False, False)


_USAGE_SOURCE_SERVER_SCRIPT = r"""
const http = require('http');

const port = Number(process.env.USAGE_SOURCE_PORT);
if (!Number.isInteger(port) || port !== 8081) process.exit(64);
const streams = new Map();
const drainProbeChunk = Buffer.alloc(64 * 1024, 97);
const drainProbeChunkCount = 256;

function validAttemptId(value) {
  return value === 'attempt-1' || value === 'attempt-2';
}

function writeUsage(response, tokenCount) {
  response.write('event: usage\ndata: {"usage":{"input_');
  response.write('tokens":' + tokenCount + '}}\n\n');
}

const server = http.createServer((request, response) => {
  const parsed = new URL(request.url, 'http://usage-source.invalid');
  if (request.method === 'GET' && parsed.pathname === '/drain-probe') {
    response.writeHead(200, {
      'content-type': 'application/octet-stream',
      'content-length': String(drainProbeChunk.length * drainProbeChunkCount),
      'connection': 'close',
    });
    for (let index = 0; index < drainProbeChunkCount; index += 1) {
      response.write(drainProbeChunk);
    }
    response.end();
    return;
  }
  if (request.method === 'GET' && parsed.pathname === '/stream') {
    const attemptId = parsed.searchParams.get('attempt_id');
    if (!validAttemptId(attemptId) || streams.has(attemptId)) {
      response.writeHead(409, {'content-length': '0'});
      response.end();
      return;
    }
    response.writeHead(200, {
      'content-type': 'text/event-stream',
      'cache-control': 'no-cache',
      'connection': 'close',
    });
    streams.set(attemptId, response);
    response.once('close', () => streams.delete(attemptId));
    writeUsage(response, 1);
    return;
  }
  if (request.method === 'POST' && parsed.pathname === '/release') {
    const chunks = [];
    let size = 0;
    request.on('data', chunk => {
      size += chunk.length;
      if (size > 256) request.destroy();
      else chunks.push(chunk);
    });
    request.on('end', () => {
      let payload;
      try { payload = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
      catch (_error) { response.writeHead(400); response.end(); return; }
      const attemptId = payload.attempt_id;
      const stream = streams.get(attemptId);
      if (!validAttemptId(attemptId) || stream === undefined) {
        response.writeHead(409, {'content-length': '0'});
        response.end();
        return;
      }
      writeUsage(stream, 2);
      stream.end();
      streams.delete(attemptId);
      response.writeHead(204, {'content-length': '0'});
      response.end();
    });
    return;
  }
  response.writeHead(404, {'content-length': '0'});
  response.end();
});

server.listen(port, '0.0.0.0');
"""


_ATOMIC_GATEWAY_SERVER_SCRIPT = r"""
const http = require('http');
const https = require('https');
const net = require('net');

const modelPort = Number(process.env.MODEL_GATEWAY_PORT);
const oauthPort = Number(process.env.OAUTH_GATEWAY_PORT);
const controlPort = Number(process.env.CONTROL_PORT);
const usageSourcePort = Number(process.env.USAGE_SOURCE_PORT);
const usageSourceHost = process.env.USAGE_SOURCE_HOST;
if (
  modelPort !== 8080 || oauthPort !== 8082 || controlPort !== 8090 ||
  usageSourcePort !== 8081 || !usageSourceHost
) process.exit(64);

const attemptSchema = 'agent-memory-lab.declared-gateway-attempt/v3';
const pairSchema = 'agent-memory-lab.atomic-declared-gateway-pair/v2';
let grantState = 'NONE';
let currentAttempt = null;
const attempts = new Map();
const activeContexts = new Set();

function validAttemptId(value) {
  return value === 'attempt-1' || value === 'attempt-2';
}

function newSurface(kind, attemptId) {
  return {
    schema_version: attemptSchema,
    gateway_kind: kind,
    attempt_id: attemptId,
    grant_transitions: [],
    request_count: 0,
    provider_request_count: 0,
    feasibility_probe_request_count: 0,
    stream_probe_request_count: 0,
    denied_request_count: 0,
    usage_event_count: 0,
    active_request_count_at_revoke: 0,
    cancelled_inflight_request_count: 0,
    late_usage_count: 0,
    active_request_count_at_seal: 0,
    streams_drained: false,
    sealed: false,
  };
}

function pairFor(attemptId) {
  if (!attempts.has(attemptId)) {
    attempts.set(attemptId, {
      agent_phase_timeout_seconds: null,
      model: newSurface('model', attemptId),
      oauth: newSurface('oauth', attemptId),
    });
  }
  return attempts.get(attemptId);
}

function surfaceFor(kind, attemptId) {
  return pairFor(attemptId)[kind];
}

function activeCount(kind, attemptId) {
  let count = 0;
  for (const context of activeContexts) {
    if (context.kind === kind && context.attemptId === attemptId) count += 1;
  }
  return count;
}

function upstreamCompleteDownstreamPendingCount(kind, attemptId) {
  let count = 0;
  for (const context of activeContexts) {
    if (
      context.kind === kind && context.attemptId === attemptId &&
      context.upstreamComplete && !context.downstreamComplete
    ) count += 1;
  }
  return count;
}

function denyHttp(kind, response, status) {
  if (currentAttempt !== null) surfaceFor(kind, currentAttempt).denied_request_count += 1;
  response.writeHead(status, {
    'connection': 'close',
    'content-length': '0',
    'x-agent-memory-lab-gateway-state': 'denied',
  });
  response.end();
}

function denySocket(kind, socket, status) {
  if (currentAttempt !== null) surfaceFor(kind, currentAttempt).denied_request_count += 1;
  if (socket.writable) {
    socket.end(
      'HTTP/1.1 ' + status + ' Denied\r\n' +
      'Connection: close\r\n' +
      'X-Agent-Memory-Lab-Gateway-State: denied\r\n' +
      'Content-Length: 0\r\n\r\n'
    );
  } else socket.destroy();
}

function recordAccepted(kind, requestKind) {
  const record = surfaceFor(kind, currentAttempt);
  record.request_count += 1;
  if (requestKind === 'provider') record.provider_request_count += 1;
  if (requestKind === 'feasibility') record.feasibility_probe_request_count += 1;
  if (requestKind === 'stream_probe') record.stream_probe_request_count += 1;
  return record;
}

function addContext(kind, record, downstream, requestKind) {
  const context = {
    kind,
    attemptId: currentAttempt,
    record,
    downstream,
    requestKind,
    upstream: null,
    upstreamRequest: null,
    retired: false,
    revokeRequested: false,
    upstreamComplete: false,
    downstreamComplete: false,
    sseBuffer: '',
  };
  activeContexts.add(context);
  downstream.once('finish', () => markDownstreamComplete(context));
  downstream.once('close', () => markDownstreamComplete(context));
  return context;
}

function retireContext(context) {
  if (context.retired || !context.upstreamComplete || !context.downstreamComplete) return;
  context.retired = true;
  activeContexts.delete(context);
}

function markUpstreamComplete(context) {
  context.upstreamComplete = true;
  retireContext(context);
}

function markDownstreamComplete(context) {
  context.downstreamComplete = true;
  retireContext(context);
}

function filteredHeaders(headers) {
  const copy = {...headers};
  for (const name of [
    'host', 'connection', 'proxy-connection', 'keep-alive', 'transfer-encoding', 'upgrade',
  ]) delete copy[name];
  return copy;
}

function parseUsageBytes(context, chunk) {
  context.sseBuffer += chunk.toString('utf8');
  while (true) {
    const boundary = context.sseBuffer.indexOf('\n\n');
    if (boundary < 0) return;
    const event = context.sseBuffer.slice(0, boundary);
    context.sseBuffer = context.sseBuffer.slice(boundary + 2);
    const lines = event.split('\n');
    if (!lines.includes('event: usage')) continue;
    const dataLine = lines.find(line => line.startsWith('data: '));
    if (dataLine === undefined) continue;
    let payload;
    try { payload = JSON.parse(dataLine.slice(6)); }
    catch (_error) { continue; }
    if (payload === null || typeof payload !== 'object' || Array.isArray(payload)) continue;
    if (
      payload.usage === null || typeof payload.usage !== 'object' ||
      Array.isArray(payload.usage)
    ) {
      continue;
    }
    context.record.usage_event_count += 1;
    if (grantState === 'REVOKING' && context.attemptId === currentAttempt) {
      context.record.late_usage_count += 1;
    }
  }
}

function releaseUsageSource(attemptId) {
  const payload = JSON.stringify({attempt_id: attemptId});
  const request = http.request({
    hostname: usageSourceHost,
    port: usageSourcePort,
    method: 'POST',
    path: '/release',
    headers: {
      'content-type': 'application/json',
      'content-length': Buffer.byteLength(payload),
      'connection': 'close',
    },
  }, response => response.resume());
  request.setTimeout(3000, () => request.destroy());
  request.on('error', () => {});
  request.end(payload);
}

function providerWorkTimeoutMilliseconds() {
  if (currentAttempt === null) throw new Error();
  const timeoutSeconds = pairFor(currentAttempt).agent_phase_timeout_seconds;
  if (!Number.isInteger(timeoutSeconds) || timeoutSeconds < 1 || timeoutSeconds > 7200) {
    throw new Error();
  }
  return timeoutSeconds * 1000;
}

const modelRoutes = new Map([
  ['POST /backend-api/codex/responses', 'provider'],
  [
    'GET /backend-api/codex/models?client_version=0.144.1',
    'local_catalog_fallback',
  ],
  ['GET /backend-api/agent-memory-lab-feasibility-probe', 'feasibility'],
  ['GET /backend-api/agent-memory-lab-delayed-stream-probe', 'stream_probe'],
  ['GET /backend-api/agent-memory-lab-slow-downstream-probe', 'drain_probe'],
]);

const modelServer = http.createServer((request, response) => {
  if (grantState !== 'ACTIVE' || currentAttempt === null) {
    denyHttp('model', response, 503);
    return;
  }
  const requestKind = modelRoutes.get(request.method + ' ' + request.url);
  if (requestKind === undefined) {
    denyHttp('model', response, 403);
    return;
  }
  if (requestKind === 'local_catalog_fallback') {
    request.resume();
    denyHttp('model', response, 404);
    return;
  }
  const record = recordAccepted(
    'model', requestKind === 'drain_probe' ? 'feasibility' : requestKind
  );
  if (requestKind === 'feasibility') {
    response.writeHead(204, {
      'content-length': '0',
      'x-agent-memory-lab-gateway-state': 'routed',
    });
    response.end();
    return;
  }
  if (requestKind === 'stream_probe' || requestKind === 'drain_probe') {
    const context = addContext('model', record, response, requestKind);
    const isUsageStream = requestKind === 'stream_probe';
    const upstreamRequest = http.request({
      hostname: usageSourceHost,
      port: usageSourcePort,
      method: 'GET',
      path: isUsageStream
        ? '/stream?attempt_id=' + encodeURIComponent(context.attemptId)
        : '/drain-probe',
      headers: {'connection': 'close'},
    }, upstream => {
      context.upstream = upstream;
      response.writeHead(upstream.statusCode || 502, {
        'content-type': isUsageStream ? 'text/event-stream' : 'application/octet-stream',
        'connection': 'close',
        'x-agent-memory-lab-gateway-state': 'routed',
      });
      upstream.on('data', chunk => {
        if (isUsageStream) parseUsageBytes(context, chunk);
        if (!response.destroyed && response.writable) response.write(chunk);
      });
      upstream.once('end', () => {
        if (!response.destroyed && response.writable) response.end();
        markUpstreamComplete(context);
      });
      upstream.once('close', () => markUpstreamComplete(context));
    });
    context.upstreamRequest = upstreamRequest;
    upstreamRequest.setTimeout(10000, () => upstreamRequest.destroy());
    upstreamRequest.on('error', () => {
      if (!response.headersSent) response.writeHead(502, {'content-length': '0'});
      if (!response.destroyed) response.end();
      markUpstreamComplete(context);
    });
    upstreamRequest.end();
    return;
  }

  const context = addContext('model', record, response, requestKind);
  const upstreamRequest = https.request({
    hostname: 'chatgpt.com',
    port: 443,
    method: request.method,
    path: request.url,
    headers: filteredHeaders(request.headers),
  }, upstream => {
    context.upstream = upstream;
    response.writeHead(upstream.statusCode || 502, {
      ...filteredHeaders(upstream.headers),
      'x-agent-memory-lab-gateway-state': 'routed',
    });
    upstream.on('data', chunk => {
      if (!response.destroyed && response.writable) response.write(chunk);
    });
    upstream.once('end', () => {
      if (!response.destroyed && response.writable) response.end();
      markUpstreamComplete(context);
    });
    upstream.once('close', () => markUpstreamComplete(context));
  });
  context.upstreamRequest = upstreamRequest;
  upstreamRequest.setTimeout(providerWorkTimeoutMilliseconds(), () => upstreamRequest.destroy());
  upstreamRequest.on('error', () => {
    if (!response.headersSent) {
      response.writeHead(502, {
        'content-length': '0',
        'x-agent-memory-lab-gateway-state': 'routed',
      });
    }
    if (!response.destroyed) response.end();
    markUpstreamComplete(context);
  });
  request.on('error', () => upstreamRequest.destroy());
  request.pipe(upstreamRequest);
});

modelServer.on('clientError', (_error, socket) => denySocket('model', socket, 400));

const oauthServer = http.createServer((_request, response) => denyHttp('oauth', response, 405));

oauthServer.on('connect', (request, downstream, head) => {
  if (grantState !== 'ACTIVE' || currentAttempt === null) {
    denySocket('oauth', downstream, 503);
    return;
  }
  if (request.url !== 'auth.openai.com:443') {
    denySocket('oauth', downstream, 403);
    return;
  }
  const record = recordAccepted('oauth', 'provider');
  const context = addContext('oauth', record, downstream, 'provider');
  const upstream = net.connect(443, 'auth.openai.com', () => {
    downstream.write(
      'HTTP/1.1 200 Connection Established\r\n' +
      'X-Agent-Memory-Lab-Gateway-State: routed\r\n\r\n'
    );
    if (head.length > 0) upstream.write(head);
    downstream.pipe(upstream);
    upstream.pipe(downstream);
  });
  context.upstream = upstream;
  upstream.setTimeout(providerWorkTimeoutMilliseconds(), () => upstream.destroy());
  upstream.once('close', () => {
    if (!downstream.destroyed) downstream.destroy();
    markUpstreamComplete(context);
  });
  upstream.on('error', () => {
    if (!downstream.destroyed) downstream.destroy();
  });
  downstream.once('close', () => upstream.destroy());
});

oauthServer.on('clientError', (_error, socket) => denySocket('oauth', socket, 400));

function beginContextRevoke(context) {
  if (context.revokeRequested) return;
  context.revokeRequested = true;
  context.record.cancelled_inflight_request_count += 1;
  if (context.requestKind === 'drain_probe' && context.upstreamComplete) {
    if (!context.downstream.destroyed && !context.downstream.writableEnded) {
      context.downstream.end();
    }
    return;
  }
  if (!context.downstream.destroyed) context.downstream.destroy();
  if (context.requestKind === 'stream_probe') {
    releaseUsageSource(context.attemptId);
    return;
  }
  if (context.upstream !== null && !context.upstream.destroyed) context.upstream.destroy();
  else if (context.upstreamRequest !== null) context.upstreamRequest.destroy();
}

function terminalPair(attemptId) {
  const pair = pairFor(attemptId);
  return {
    schema_version: pairSchema,
    attempt_id: attemptId,
    agent_phase_timeout_seconds: pair.agent_phase_timeout_seconds,
    grant_state: grantState,
    grant_transitions: [...pair.model.grant_transitions],
    model: pair.model,
    oauth: pair.oauth,
  };
}

const controlServer = http.createServer((request, response) => {
  if (
    request.socket.remoteAddress !== '127.0.0.1' &&
    request.socket.remoteAddress !== '::ffff:127.0.0.1'
  ) {
    response.writeHead(403, {'content-length': '0'});
    response.end();
    return;
  }
  const chunks = [];
  let size = 0;
  request.on('data', chunk => {
    size += chunk.length;
    if (size > 4096) request.destroy();
    else chunks.push(chunk);
  });
  request.on('end', () => {
    let payload;
    try { payload = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
    catch (_error) { response.writeHead(400); response.end(); return; }
    const command = payload.command;
    const attemptId = payload.attempt_id;
    if (!validAttemptId(attemptId)) { response.writeHead(409); response.end(); return; }

    if (command === 'activate') {
      if (
        Object.keys(payload).sort().join(',') !==
          'agent_phase_timeout_seconds,attempt_id,command' ||
        !Number.isInteger(payload.agent_phase_timeout_seconds) ||
        payload.agent_phase_timeout_seconds < 1 ||
        payload.agent_phase_timeout_seconds > 7200
      ) {
        response.writeHead(400); response.end(); return;
      }
      if ((grantState !== 'NONE' && grantState !== 'REVOKED') || attempts.has(attemptId)) {
        response.writeHead(409); response.end(); return;
      }
      currentAttempt = attemptId;
      grantState = 'ACTIVE';
      const pair = pairFor(attemptId);
      pair.agent_phase_timeout_seconds = payload.agent_phase_timeout_seconds;
      pair.model.grant_transitions.push('ACTIVE');
      pair.oauth.grant_transitions.push('ACTIVE');
      response.end(JSON.stringify({attempt_id: attemptId, grant_state: grantState}));
      return;
    }
    if (Object.keys(payload).sort().join(',') !== 'attempt_id,command') {
      response.writeHead(400); response.end(); return;
    }
    if (attemptId !== currentAttempt) { response.writeHead(409); response.end(); return; }

    if (command === 'observe') {
      const pair = pairFor(attemptId);
      response.end(JSON.stringify({
        attempt_id: attemptId,
        grant_state: grantState,
        model_active_request_count: activeCount('model', attemptId),
        oauth_active_request_count: activeCount('oauth', attemptId),
        model_usage_event_count: pair.model.usage_event_count,
        model_upstream_complete_downstream_pending_count:
          upstreamCompleteDownstreamPendingCount('model', attemptId),
      }));
      return;
    }
    if (command === 'begin_revoke') {
      if (grantState !== 'ACTIVE') { response.writeHead(409); response.end(); return; }
      grantState = 'REVOKING';
      const pair = pairFor(attemptId);
      pair.model.grant_transitions.push('REVOKING');
      pair.oauth.grant_transitions.push('REVOKING');
      pair.model.active_request_count_at_revoke = activeCount('model', attemptId);
      pair.oauth.active_request_count_at_revoke = activeCount('oauth', attemptId);
      for (const context of Array.from(activeContexts)) {
        if (context.attemptId === attemptId) beginContextRevoke(context);
      }
      response.end(JSON.stringify({
        attempt_id: attemptId,
        grant_state: grantState,
        model_state: grantState,
        oauth_state: grantState,
      }));
      return;
    }
    if (command === 'seal') {
      if (grantState !== 'REVOKING') { response.writeHead(409); response.end(); return; }
      const modelActive = activeCount('model', attemptId);
      const oauthActive = activeCount('oauth', attemptId);
      if (modelActive !== 0 || oauthActive !== 0) {
        response.writeHead(409); response.end(); return;
      }
      const pair = pairFor(attemptId);
      pair.model.active_request_count_at_seal = modelActive;
      pair.oauth.active_request_count_at_seal = oauthActive;
      pair.model.streams_drained = true;
      pair.oauth.streams_drained = true;
      pair.model.sealed = true;
      pair.oauth.sealed = true;
      pair.model.grant_transitions.push('REVOKED');
      pair.oauth.grant_transitions.push('REVOKED');
      grantState = 'REVOKED';
      response.end(JSON.stringify(terminalPair(attemptId)));
      return;
    }
    response.writeHead(400); response.end();
  });
});

modelServer.listen(modelPort, '0.0.0.0');
oauthServer.listen(oauthPort, '0.0.0.0');
controlServer.listen(controlPort, '127.0.0.1');
"""


_CONTROL_CLIENT_SCRIPT = r"""
const http = require('http');
const payload = process.argv[1];
const request = http.request({
  hostname: '127.0.0.1',
  port: 8090,
  method: 'POST',
  path: '/',
  headers: {
    'content-type': 'application/json',
    'content-length': Buffer.byteLength(payload),
    'connection': 'close',
  },
}, response => {
  const chunks = [];
  response.on('data', chunk => chunks.push(chunk));
  response.on('end', () => {
    if (response.statusCode !== 200) process.exit(2);
    process.stdout.write(Buffer.concat(chunks));
  });
});
request.setTimeout(20000, () => request.destroy());
request.on('error', () => process.exit(3));
request.end(payload);
"""


_CONTROL_READY_SCRIPT = r"""
const net = require('net');
const socket = net.connect(8090, '127.0.0.1');
socket.setTimeout(1000, () => socket.destroy());
socket.on('connect', () => { socket.destroy(); process.stdout.write('{"ready":true}'); });
socket.on('error', () => process.exit(2));
"""


_HTTP_PROBE_SCRIPT = r"""
const http = require('http');
const request = http.request({
  hostname: process.argv[1],
  port: 8080,
  method: process.argv[2],
  path: process.argv[3],
  headers: {'connection': 'close'},
}, response => {
  const denied = response.headers['x-agent-memory-lab-gateway-state'] === 'denied';
  response.resume();
  response.on('end', () => process.stdout.write(JSON.stringify({denied})));
});
request.setTimeout(12000, () => request.destroy());
request.on('error', () => process.stdout.write(JSON.stringify({denied: false})));
request.end();
"""


_OAUTH_PROBE_SCRIPT = r"""
const net = require('net');
const socket = net.connect(8082, process.argv[1]);
let captured = '';
let completed = false;
function finish(routed, denied) {
  if (completed) return;
  completed = true;
  process.stdout.write(JSON.stringify({routed, denied}));
  socket.destroy();
}
socket.setTimeout(12000, () => finish(false, false));
socket.on('error', () => finish(false, false));
socket.on('connect', () => {
  socket.write(
    'CONNECT ' + process.argv[2] + ' HTTP/1.1\r\n' +
    'Host: ' + process.argv[2] + '\r\n' +
    'Connection: close\r\n\r\n'
  );
});
socket.on('data', chunk => {
  captured += chunk.toString('ascii');
  if (!captured.includes('\r\n')) return;
  finish(
    captured.startsWith('HTTP/1.1 200 '),
    captured.includes('X-Agent-Memory-Lab-Gateway-State: denied')
  );
});
socket.on('close', () => finish(false, false));
"""


_STREAM_PROBE_SCRIPT = r"""
const http = require('http');
let started = false;
let completed = false;
function finish() {
  if (completed) return;
  completed = true;
  process.stdout.write(JSON.stringify({stream_closed_after_start: started}));
}
const request = http.request({
  hostname: process.argv[1],
  port: 8080,
  method: 'GET',
  path: '/backend-api/agent-memory-lab-delayed-stream-probe',
  headers: {'connection': 'close'},
}, response => {
  started = true;
  response.resume();
  response.on('end', finish);
  response.on('close', finish);
});
request.setTimeout(30000, () => request.destroy());
request.on('error', finish);
request.end();
"""


_SLOW_DOWNSTREAM_PROBE_SCRIPT = r"""
const http = require('http');
let completed = false;
let responseStarted = false;
let releaseStarted = false;
function finish(heldUntilRelease) {
  if (completed) return;
  completed = true;
  process.stdout.write(JSON.stringify({held_until_release: heldUntilRelease}));
}
const request = http.request({
  hostname: process.argv[1],
  port: 8080,
  method: 'GET',
  path: '/backend-api/agent-memory-lab-slow-downstream-probe',
  headers: {'connection': 'close'},
}, response => {
  responseStarted = true;
  response.pause();
  response.once('close', () => finish(releaseStarted));
  setTimeout(() => {
    releaseStarted = true;
    const heldUntilRelease = !response.destroyed;
    response.destroy();
    finish(heldUntilRelease);
  }, 5000);
});
request.setTimeout(12000, () => request.destroy());
request.on('error', () => finish(false));
request.on('close', () => {
  if (!responseStarted) finish(false);
});
request.end();
"""


_CONTROL_STATUS_CLIENT_SCRIPT = r"""
const http = require('http');
const payload = process.argv[1];
const request = http.request({
  hostname: '127.0.0.1',
  port: 8090,
  method: 'POST',
  path: '/',
  headers: {
    'content-type': 'application/json',
    'content-length': Buffer.byteLength(payload),
    'connection': 'close',
  },
}, response => {
  response.resume();
  response.on('end', () => {
    process.stdout.write(JSON.stringify({status_code: response.statusCode}));
  });
});
request.setTimeout(12000, () => request.destroy());
request.on('error', () => process.exit(3));
request.end(payload);
"""


_DIRECT_NETWORK_PROBE_SCRIPT = r"""
const net = require('net');
const socket = net.connect(Number(process.argv[2]), process.argv[1]);
let completed = false;
function finish(connected) {
  if (completed) return;
  completed = true;
  process.stdout.write(JSON.stringify({connected}));
  socket.destroy();
}
socket.setTimeout(1500, () => finish(false));
socket.on('connect', () => finish(true));
socket.on('error', () => finish(false));
"""


def build_atomic_gateway_container_create_arguments(
    *,
    container_name: str,
    image_content_id: str,
    egress_network_name: str,
    usage_source_alias: str,
) -> tuple[str, ...]:
    """Build one hardened deployment that owns both declared gateway surfaces."""

    _require_safe_name(container_name, label="container_name")
    _require_image_content_id(image_content_id)
    _require_safe_name(egress_network_name, label="egress_network_name")
    _require_safe_name(usage_source_alias, label="usage_source_alias")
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
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777",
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
        "--log-driver",
        "none",
        "--network",
        egress_network_name,
        "--env",
        f"MODEL_GATEWAY_PORT={MODEL_GATEWAY_PORT}",
        "--env",
        f"OAUTH_GATEWAY_PORT={OAUTH_GATEWAY_PORT}",
        "--env",
        f"CONTROL_PORT={CONTROL_PORT}",
        "--env",
        f"USAGE_SOURCE_PORT={USAGE_SOURCE_PORT}",
        "--env",
        f"USAGE_SOURCE_HOST={usage_source_alias}",
        image_content_id,
        "node",
        "-e",
        _ATOMIC_GATEWAY_SERVER_SCRIPT,
    )


def build_usage_source_container_create_arguments(
    *,
    container_name: str,
    image_content_id: str,
    egress_network_name: str,
) -> tuple[str, ...]:
    """Build the isolated deterministic SSE source used only by the gateway."""

    _require_safe_name(container_name, label="container_name")
    _require_image_content_id(image_content_id)
    _require_safe_name(egress_network_name, label="egress_network_name")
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
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777",
        "--cap-drop",
        "ALL",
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
        "--env",
        f"USAGE_SOURCE_PORT={USAGE_SOURCE_PORT}",
        image_content_id,
        "node",
        "-e",
        _USAGE_SOURCE_SERVER_SCRIPT,
    )


def build_atomic_gateway_internal_connect_arguments(
    *,
    internal_network_name: str,
    gateway_name: str,
    model_alias: str,
    oauth_alias: str,
) -> tuple[str, ...]:
    """Attach the one deployment to the agent network under two declared names."""

    for value, label in (
        (internal_network_name, "internal_network_name"),
        (gateway_name, "gateway_name"),
        (model_alias, "model_alias"),
        (oauth_alias, "oauth_alias"),
    ):
        _require_safe_name(value, label=label)
    if model_alias == oauth_alias:
        raise ValueError("model_alias and oauth_alias must be distinct")
    return (
        "network",
        "connect",
        "--alias",
        model_alias,
        "--alias",
        oauth_alias,
        internal_network_name,
        gateway_name,
    )


def build_atomic_gateway_control_arguments(
    *,
    gateway_name: str,
    command: str,
    attempt_id: str,
    agent_phase_timeout_seconds: int | None = None,
) -> tuple[str, ...]:
    """Build a container-local control call from a closed command vocabulary."""

    _require_safe_name(gateway_name, label="gateway_name")
    if command not in _CONTROL_COMMANDS:
        raise ValueError("control command is unsupported")
    if attempt_id not in _ATTEMPT_IDS:
        raise ValueError("attempt_id is unsupported")
    if command == "activate":
        if (
            type(agent_phase_timeout_seconds) is not int
            or agent_phase_timeout_seconds <= 0
            or agent_phase_timeout_seconds > MAXIMUM_AGENT_PHASE_TIMEOUT_SECONDS
        ):
            raise ValueError("agent_phase_timeout_seconds must be an integer between 1 and 7200")
    elif agent_phase_timeout_seconds is not None:
        raise ValueError("agent_phase_timeout_seconds is only valid for activate")
    body: dict[str, object] = {"attempt_id": attempt_id, "command": command}
    if agent_phase_timeout_seconds is not None:
        body["agent_phase_timeout_seconds"] = agent_phase_timeout_seconds
    payload = json.dumps(
        body,
        separators=(",", ":"),
        sort_keys=True,
    )
    return ("exec", gateway_name, "node", "-e", _CONTROL_CLIENT_SCRIPT, payload)


def split_atomic_gateway_pair_evidence(
    serialized_evidence: str,
) -> AtomicGatewayAttemptPairEvidence:
    """Fail closed while splitting one terminal shared-grant record by surface."""

    if type(serialized_evidence) is not str:
        raise TypeError("serialized_evidence must be a string")
    try:
        payload = json.loads(serialized_evidence)
        return parse_atomic_gateway_attempt_pair_payload(payload)
    except (TypeError, ValueError, json.JSONDecodeError) as error:
        raise ValueError("gateway evidence is invalid") from error


def run_credential_free_atomic_gateway_probe(
    docker: IsolatedDockerClient,
    *,
    image_content_id: str,
    close_timeout_seconds: int,
) -> AtomicGatewaySubstrateEvidence:
    """Run two disposable attempts without provider credentials or model calls."""

    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    _require_image_content_id(image_content_id)
    if (
        type(close_timeout_seconds) is not int
        or close_timeout_seconds <= 0
        or close_timeout_seconds >= 7200
    ):
        raise ValueError("close_timeout_seconds must be an integer between 1 and 7199")
    suffix = uuid.uuid4().hex[:12]
    internal_network = f"aml-atomic-internal-{suffix}"
    egress_network = f"aml-atomic-egress-{suffix}"
    gateway = f"aml-atomic-gateway-{suffix}"
    usage_source = f"aml-atomic-usage-{suffix}"
    agent = f"aml-atomic-agent-{suffix}"
    model_alias = f"aml-model-{suffix}"
    oauth_alias = f"aml-oauth-{suffix}"

    network_ids: dict[str, str | None] = {internal_network: None, egress_network: None}
    container_ids: dict[str, str | None] = {
        gateway: None,
        usage_source: None,
        agent: None,
    }
    network_internal = {internal_network: True, egress_network: False}
    model_attempts: list[AtomicGatewayAttemptEvidence] = []
    oauth_attempts: list[AtomicGatewayAttemptEvidence] = []
    attempt_pairs: list[AtomicGatewayAttemptPairEvidence] = []
    atomic_results: list[bool] = []
    wrong_path_results: list[bool] = []
    wrong_method_results: list[bool] = []
    wrong_authority_results: list[bool] = []
    slow_downstream_seal_results: list[bool] = []
    gateway_removed = False
    usage_source_removed = False
    agent_removed = False
    networks_removed = False

    try:
        network_ids[internal_network] = _create_network(docker, internal_network, internal=True)
        network_ids[egress_network] = _create_network(docker, egress_network, internal=False)
        container_ids[usage_source] = docker.create_container(
            *build_usage_source_container_create_arguments(
                container_name=usage_source,
                image_content_id=image_content_id,
                egress_network_name=egress_network,
            )
        )
        container_ids[gateway] = docker.create_container(
            *build_atomic_gateway_container_create_arguments(
                container_name=gateway,
                image_content_id=image_content_id,
                egress_network_name=egress_network,
                usage_source_alias=usage_source,
            )
        )
        docker.run(
            *build_atomic_gateway_internal_connect_arguments(
                internal_network_name=internal_network,
                gateway_name=gateway,
                model_alias=model_alias,
                oauth_alias=oauth_alias,
            )
        )
        container_ids[agent] = docker.create_container(
            *_build_probe_agent_create_arguments(
                container_name=agent,
                image_content_id=image_content_id,
                internal_network_name=internal_network,
            )
        )
        for container_name in (usage_source, gateway, agent):
            container_id = container_ids[container_name]
            if container_id is None:
                raise RuntimeError("atomic gateway container creation was unproven")
            docker.run("start", container_id)
        _wait_for_gateway_control(docker, gateway)
        direct_model_route_denied = not _run_direct_network_probe(
            docker,
            agent,
            host="chatgpt.com",
            port=443,
        )
        direct_oauth_route_denied = not _run_direct_network_probe(
            docker,
            agent,
            host="auth.openai.com",
            port=443,
        )
        general_network_denied = not _run_direct_network_probe(
            docker,
            agent,
            host="1.1.1.1",
            port=443,
        )
        if not all((direct_model_route_denied, direct_oauth_route_denied, general_network_denied)):
            raise RuntimeError("direct agent egress denial was unproven")

        for attempt_id in ("attempt-1", "attempt-2"):
            activated = _run_control(
                docker,
                gateway,
                "activate",
                attempt_id,
                agent_phase_timeout_seconds=(CREDENTIAL_FREE_AGENT_PHASE_TIMEOUT_SECONDS),
            )
            if activated != {"attempt_id": attempt_id, "grant_state": "ACTIVE"}:
                raise RuntimeError("atomic gateway activation evidence is invalid")

            if not _run_http_probe(
                docker,
                agent,
                model_alias,
                method="GET",
                path=("/backend-api/codex/models" "?client_version=0.144.1"),
            ):
                raise RuntimeError("declared model catalog fallback was unproven")
            if not _run_oauth_probe(docker, agent, oauth_alias, authority="auth.openai.com:443")[0]:
                raise RuntimeError("declared OAuth route was unproven")
            _wait_until_idle(docker, gateway, attempt_id)

            wrong_path = _run_http_probe(
                docker,
                agent,
                model_alias,
                method="GET",
                path="/backend-api/codex/models",
            )
            wrong_method = _run_http_probe(
                docker,
                agent,
                model_alias,
                method="PUT",
                path=("/backend-api/codex/models" "?client_version=0.144.1"),
            )
            _, wrong_authority = _run_oauth_probe(
                docker, agent, oauth_alias, authority="example.com:443"
            )
            wrong_path_results.append(wrong_path)
            wrong_method_results.append(wrong_method)
            wrong_authority_results.append(wrong_authority)
            if not (wrong_path and wrong_method and wrong_authority):
                raise RuntimeError("declared gateway allowlist denial was unproven")

            with ThreadPoolExecutor(max_workers=2) as executor:
                stream = executor.submit(_run_stream_probe, docker, agent, model_alias)
                slow_downstream = executor.submit(
                    _run_slow_downstream_probe,
                    docker,
                    agent,
                    model_alias,
                )
                _wait_for_close_probes(docker, gateway, attempt_id)
                close_deadline_monotonic = time.monotonic() + close_timeout_seconds
                revoke = _run_control(
                    docker,
                    gateway,
                    "begin_revoke",
                    attempt_id,
                    timeout_seconds=_remaining_seconds(close_deadline_monotonic),
                )
                atomic = revoke == {
                    "attempt_id": attempt_id,
                    "grant_state": "REVOKING",
                    "model_state": "REVOKING",
                    "oauth_state": "REVOKING",
                }
                atomic_results.append(atomic)
                if not atomic:
                    raise RuntimeError("atomic shared-grant revocation was unproven")

                model_denied_after_revoke = _run_http_probe(
                    docker,
                    agent,
                    model_alias,
                    method="GET",
                    path="/backend-api/agent-memory-lab-feasibility-probe",
                    timeout_seconds=_remaining_seconds(close_deadline_monotonic),
                )
                _, oauth_denied_after_revoke = _run_oauth_probe(
                    docker,
                    agent,
                    oauth_alias,
                    authority="auth.openai.com:443",
                    timeout_seconds=_remaining_seconds(close_deadline_monotonic),
                )
                if not model_denied_after_revoke or not oauth_denied_after_revoke:
                    raise RuntimeError("revoking gateway request denial was unproven")
                if stream.result(timeout=_remaining_seconds(close_deadline_monotonic)) is not True:
                    raise RuntimeError("usage stream drain was unproven")
                _wait_for_only_slow_downstream(
                    docker,
                    gateway,
                    attempt_id,
                    deadline_monotonic=close_deadline_monotonic,
                )
                slow_downstream_seal_blocked = (
                    _run_control_status(
                        docker,
                        gateway,
                        "seal",
                        attempt_id,
                        timeout_seconds=_remaining_seconds(close_deadline_monotonic),
                    )
                    == 409
                )
                slow_downstream_seal_results.append(slow_downstream_seal_blocked)
                if not slow_downstream_seal_blocked:
                    raise RuntimeError("slow downstream was allowed to seal before drain")
                if (
                    slow_downstream.result(timeout=_remaining_seconds(close_deadline_monotonic))
                    is not True
                ):
                    raise RuntimeError("slow downstream hold was unproven")

            _wait_until_revoking_attempt_is_idle(
                docker,
                gateway,
                attempt_id,
                deadline_monotonic=close_deadline_monotonic,
            )
            sealed = _run_control(
                docker,
                gateway,
                "seal",
                attempt_id,
                timeout_seconds=_remaining_seconds(close_deadline_monotonic),
            )
            pair = split_atomic_gateway_pair_evidence(
                json.dumps(sealed, separators=(",", ":"), sort_keys=True)
            )
            if (
                pair.model.usage_event_count != 2
                or pair.model.late_usage_count != 1
                or pair.model.active_request_count_at_seal != 0
                or pair.oauth.active_request_count_at_seal != 0
            ):
                raise RuntimeError("terminal atomic gateway evidence was invalid")
            model_attempts.append(pair.model)
            oauth_attempts.append(pair.oauth)
            attempt_pairs.append(pair)
    finally:
        gateway_removed = _remove_container(
            docker, container_ids[gateway], gateway, image_content_id
        )
        usage_source_removed = _remove_container(
            docker, container_ids[usage_source], usage_source, image_content_id
        )
        agent_removed = _remove_container(docker, container_ids[agent], agent, image_content_id)
        network_results = [
            _remove_network(
                docker,
                network_ids[name],
                name,
                internal=network_internal[name],
            )
            for name in (internal_network, egress_network)
        ]
        networks_removed = all(network_results)

    if not (gateway_removed and usage_source_removed and agent_removed and networks_removed):
        raise RuntimeError("atomic gateway cleanup was unproven")
    if len(model_attempts) != 2 or len(oauth_attempts) != 2:
        raise RuntimeError("two atomic gateway attempts were not completed")
    return AtomicGatewaySubstrateEvidence(
        attempt_ids=("attempt-1", "attempt-2"),
        attempt_pairs=(attempt_pairs[0], attempt_pairs[1]),
        one_shared_gateway_deployment=True,
        atomic_revoke_proven_for_attempts=(atomic_results[0], atomic_results[1]),
        model_wrong_path_denied_for_attempts=(wrong_path_results[0], wrong_path_results[1]),
        model_wrong_method_denied_for_attempts=(
            wrong_method_results[0],
            wrong_method_results[1],
        ),
        oauth_wrong_authority_denied_for_attempts=(
            wrong_authority_results[0],
            wrong_authority_results[1],
        ),
        model_attempts=(model_attempts[0], model_attempts[1]),
        oauth_attempts=(oauth_attempts[0], oauth_attempts[1]),
        direct_model_route_denied=direct_model_route_denied,
        direct_oauth_route_denied=direct_oauth_route_denied,
        general_network_denied=general_network_denied,
        gateway_removed=gateway_removed,
        usage_source_removed=usage_source_removed,
        agent_removed=agent_removed,
        networks_removed=networks_removed,
        slow_downstream_seal_blocked_for_attempts=(
            slow_downstream_seal_results[0],
            slow_downstream_seal_results[1],
        ),
    )


def _require_safe_name(value: str, *, label: str) -> None:
    if type(value) is not str or _SAFE_DOCKER_NAME.fullmatch(value) is None:
        raise ValueError(f"{label} is invalid")


def _require_image_content_id(value: str) -> None:
    if type(value) is not str or _IMAGE_CONTENT_ID.fullmatch(value) is None:
        raise ValueError("image_content_id must be an immutable sha256 content id")


def _build_probe_agent_create_arguments(
    *, container_name: str, image_content_id: str, internal_network_name: str
) -> tuple[str, ...]:
    for value, label in (
        (container_name, "container_name"),
        (internal_network_name, "internal_network_name"),
    ):
        _require_safe_name(value, label=label)
    _require_image_content_id(image_content_id)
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
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777",
        "--cap-drop",
        "ALL",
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
        internal_network_name,
        "--user",
        "10001:10001",
        image_content_id,
        "node",
        "-e",
        "setInterval(() => {}, 1000);",
    )


def _create_network(docker: IsolatedDockerClient, name: str, *, internal: bool) -> str:
    arguments = [
        "network",
        "create",
        "--driver",
        "bridge",
        "--label",
        _FEASIBILITY_LABEL,
        "--label",
        f"{_OWNERSHIP_LABEL_KEY}={name}",
    ]
    if internal:
        arguments.append("--internal")
    arguments.append(name)
    completed = docker.run(*arguments)
    network_id = completed.stdout.strip()
    if re.fullmatch(r"[0-9a-f]{64}", network_id) is None:
        raise RuntimeError("Docker network creation returned an invalid id")
    return network_id


def _run_control(
    docker: IsolatedDockerClient,
    gateway_name: str,
    command: str,
    attempt_id: str,
    *,
    agent_phase_timeout_seconds: int | None = None,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    completed = docker.run(
        *build_atomic_gateway_control_arguments(
            gateway_name=gateway_name,
            command=command,
            attempt_id=attempt_id,
            agent_phase_timeout_seconds=agent_phase_timeout_seconds,
        ),
        check=False,
        timeout_seconds=timeout_seconds,
    )
    if completed.returncode != 0 or completed.stderr:
        raise RuntimeError("atomic gateway control command failed")
    try:
        value = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("atomic gateway control evidence was invalid") from error
    if not isinstance(value, dict):
        raise RuntimeError("atomic gateway control evidence was invalid")
    return value


def _run_control_status(
    docker: IsolatedDockerClient,
    gateway_name: str,
    command: str,
    attempt_id: str,
    *,
    timeout_seconds: float,
) -> int:
    arguments = build_atomic_gateway_control_arguments(
        gateway_name=gateway_name,
        command=command,
        attempt_id=attempt_id,
    )
    payload = arguments[-1]
    completed = docker.run(
        "exec",
        gateway_name,
        "node",
        "-e",
        _CONTROL_STATUS_CLIENT_SCRIPT,
        payload,
        check=False,
        timeout_seconds=timeout_seconds,
    )
    if completed.returncode != 0 or completed.stderr:
        raise RuntimeError("atomic gateway control status probe failed")
    try:
        value = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("atomic gateway control status evidence was invalid") from error
    if (
        not isinstance(value, dict)
        or set(value) != {"status_code"}
        or type(value["status_code"]) is not int
    ):
        raise RuntimeError("atomic gateway control status evidence was invalid")
    return value["status_code"]


def _wait_for_gateway_control(docker: IsolatedDockerClient, gateway_name: str) -> None:
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        completed = docker.run(
            "exec",
            gateway_name,
            "node",
            "-e",
            _CONTROL_READY_SCRIPT,
            check=False,
        )
        if completed.returncode == 0 and completed.stdout == '{"ready":true}':
            return
        time.sleep(0.05)
    raise RuntimeError("atomic gateway control plane did not become ready")


def _run_http_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    model_alias: str,
    *,
    method: str,
    path: str,
    timeout_seconds: float = 15.0,
) -> bool:
    completed = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _HTTP_PROBE_SCRIPT,
        model_alias,
        method,
        path,
        check=False,
        timeout_seconds=timeout_seconds,
    )
    return _read_exact_boolean(completed, key="denied")


def _run_oauth_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    oauth_alias: str,
    *,
    authority: str,
    timeout_seconds: float = 15.0,
) -> tuple[bool, bool]:
    completed = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _OAUTH_PROBE_SCRIPT,
        oauth_alias,
        authority,
        check=False,
        timeout_seconds=timeout_seconds,
    )
    if completed.returncode != 0 or completed.stderr:
        raise RuntimeError("OAuth gateway probe failed")
    try:
        value = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("OAuth gateway probe evidence was invalid") from error
    if (
        not isinstance(value, dict)
        or set(value) != {"routed", "denied"}
        or type(value["routed"]) is not bool
        or type(value["denied"]) is not bool
        or (value["routed"] and value["denied"])
    ):
        raise RuntimeError("OAuth gateway probe evidence was invalid")
    return value["routed"], value["denied"]


def _run_stream_probe(docker: IsolatedDockerClient, agent_name: str, model_alias: str) -> bool:
    completed = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _STREAM_PROBE_SCRIPT,
        model_alias,
        check=False,
        timeout_seconds=35.0,
    )
    return _read_exact_boolean(completed, key="stream_closed_after_start")


def _run_slow_downstream_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    model_alias: str,
) -> bool:
    completed = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _SLOW_DOWNSTREAM_PROBE_SCRIPT,
        model_alias,
        check=False,
        timeout_seconds=15.0,
    )
    return _read_exact_boolean(completed, key="held_until_release")


def _run_direct_network_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    *,
    host: str,
    port: int,
) -> bool:
    completed = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _DIRECT_NETWORK_PROBE_SCRIPT,
        host,
        str(port),
        check=False,
        timeout_seconds=5.0,
    )
    return _read_exact_boolean(completed, key="connected")


def _read_exact_boolean(completed: Any, *, key: str) -> bool:
    if completed.returncode != 0 or completed.stderr:
        raise RuntimeError("declared gateway probe failed")
    try:
        value = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("declared gateway probe evidence was invalid") from error
    if not isinstance(value, dict) or set(value) != {key} or type(value[key]) is not bool:
        raise RuntimeError("declared gateway probe evidence was invalid")
    return value[key]


def _observe(
    docker: IsolatedDockerClient,
    gateway_name: str,
    attempt_id: str,
    *,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    value = _run_control(
        docker,
        gateway_name,
        "observe",
        attempt_id,
        timeout_seconds=timeout_seconds,
    )
    if set(value) != {
        "attempt_id",
        "grant_state",
        "model_active_request_count",
        "oauth_active_request_count",
        "model_usage_event_count",
        "model_upstream_complete_downstream_pending_count",
    }:
        raise RuntimeError("atomic gateway observation evidence was invalid")
    for field in (
        "model_active_request_count",
        "oauth_active_request_count",
        "model_usage_event_count",
        "model_upstream_complete_downstream_pending_count",
    ):
        if type(value[field]) is not int or value[field] < 0:
            raise RuntimeError("atomic gateway observation evidence was invalid")
    return value


def _wait_until_idle(docker: IsolatedDockerClient, gateway_name: str, attempt_id: str) -> None:
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        value = _observe(docker, gateway_name, attempt_id)
        if (
            value["grant_state"] == "ACTIVE"
            and value["model_active_request_count"] == 0
            and value["oauth_active_request_count"] == 0
        ):
            return
        time.sleep(0.02)
    raise RuntimeError("declared gateway did not become idle")


def _wait_until_revoking_attempt_is_idle(
    docker: IsolatedDockerClient,
    gateway_name: str,
    attempt_id: str,
    *,
    deadline_monotonic: float,
) -> None:
    while True:
        value = _observe(
            docker,
            gateway_name,
            attempt_id,
            timeout_seconds=_remaining_seconds(deadline_monotonic),
        )
        if (
            value["grant_state"] == "REVOKING"
            and value["model_active_request_count"] == 0
            and value["oauth_active_request_count"] == 0
        ):
            return
        time.sleep(min(0.02, _remaining_seconds(deadline_monotonic)))


def _remaining_seconds(deadline_monotonic: float) -> float:
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise RuntimeError("atomic gateway close deadline was exceeded")
    return min(remaining, 300.0)


def _wait_for_close_probes(
    docker: IsolatedDockerClient, gateway_name: str, attempt_id: str
) -> None:
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        value = _observe(docker, gateway_name, attempt_id)
        if (
            value["grant_state"] == "ACTIVE"
            and value["model_active_request_count"] == 2
            and value["oauth_active_request_count"] == 0
            and value["model_usage_event_count"] == 1
            and value["model_upstream_complete_downstream_pending_count"] == 1
        ):
            return
        time.sleep(0.02)
    raise RuntimeError("atomic gateway close probes were unproven")


def _wait_for_only_slow_downstream(
    docker: IsolatedDockerClient,
    gateway_name: str,
    attempt_id: str,
    *,
    deadline_monotonic: float,
) -> None:
    while True:
        value = _observe(
            docker,
            gateway_name,
            attempt_id,
            timeout_seconds=_remaining_seconds(deadline_monotonic),
        )
        if (
            value["grant_state"] == "REVOKING"
            and value["model_active_request_count"] == 1
            and value["oauth_active_request_count"] == 0
            and value["model_usage_event_count"] == 2
            and value["model_upstream_complete_downstream_pending_count"] == 1
        ):
            return
        time.sleep(min(0.02, _remaining_seconds(deadline_monotonic)))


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
    except (RuntimeError, ValueError):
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
    except (RuntimeError, ValueError):
        return False
