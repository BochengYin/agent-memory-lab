"""Pinned Claude 2.1.185 model/OAuth gateway deployment.

This is intentionally Claude-local.  The Codex gateway has different routes,
upstreams and bootstrap semantics, so neither implementation is parameterized
as a provider-generic proxy.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient

CLAUDE_MODEL_GATEWAY_PORT = 8080
CLAUDE_OAUTH_GATEWAY_PORT = 8082
CLAUDE_GATEWAY_CONTROL_PORT = 8090
CLAUDE_MODEL_UPSTREAM_HOST = "api.anthropic.com"
CLAUDE_OAUTH_AUTHORITY = "platform.claude.com:443"
CLAUDE_MODEL_ROUTES = (
    "POST /v1/messages",
    "POST /v1/messages?beta=true",
)
CLAUDE_GATEWAY_SCHEMA_VERSION = "agent-memory-lab.claude-declared-gateway/v1"

_OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"
_FEASIBILITY_LABEL = "agent-memory-lab.feasibility=claude-declared-gateway"
_SAFE_DOCKER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_IMAGE_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_ATTEMPT_IDS = frozenset({"attempt-1", "attempt-2"})
_CONTROL_COMMANDS = frozenset(
    {
        "bootstrap_open",
        "bootstrap_close",
        "bootstrap_abort",
        "activate",
        "observe",
        "begin_revoke",
        "cancel",
        "seal",
        "finish_revoke",
    }
)


@dataclass(frozen=True)
class ClaudeGatewayBootstrapEvidence:
    subscription_login_oauth_request_count: int
    api_anthropic_denied_count: int
    other_denied_count: int
    active_request_count_at_close: int

    def __post_init__(self) -> None:
        if (
            type(self.subscription_login_oauth_request_count) is not int
            or self.subscription_login_oauth_request_count < 1
        ):
            raise ValueError("subscription login OAuth request count must be positive")
        if type(self.active_request_count_at_close) is not int:
            raise ValueError("bootstrap active request count must be an integer")
        if self.active_request_count_at_close != 0:
            raise ValueError("bootstrap gateway must be quiescent at close")
        for name in ("api_anthropic_denied_count", "other_denied_count"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError("bootstrap denied request counts must be non-negative")


@dataclass(frozen=True)
class ClaudeGatewayBootstrapAbortEvidence:
    grant_transitions: tuple[str, ...]
    cancelled_inflight_request_count: int
    active_request_count_at_abort: int
    subscription_login_oauth_request_count: int
    api_anthropic_denied_count: int
    other_denied_count: int

    def __post_init__(self) -> None:
        if self.grant_transitions != ("BOOTSTRAP", "BOOTSTRAP_REVOKING", "NONE"):
            raise ValueError("bootstrap abort transitions are invalid")
        if (
            type(self.cancelled_inflight_request_count) is not int
            or self.cancelled_inflight_request_count < 0
        ):
            raise ValueError("bootstrap cancelled request count must be non-negative")
        if type(self.active_request_count_at_abort) is not int:
            raise ValueError("bootstrap abort active request count must be an integer")
        if self.active_request_count_at_abort != 0:
            raise ValueError("bootstrap gateway must be quiescent at abort")
        for name in (
            "subscription_login_oauth_request_count",
            "api_anthropic_denied_count",
            "other_denied_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError("bootstrap request counts must be non-negative")


@dataclass(frozen=True)
class ClaudeGatewayObservation:
    attempt_id: str
    grant_state: str
    model_active_request_count: int
    oauth_active_request_count: int
    model_cancelled_inflight_request_count: int
    oauth_cancelled_inflight_request_count: int
    model_usage_event_count: int
    model_late_usage_count: int
    oauth_late_usage_count: int
    model_unknown_late_usage_count: int
    oauth_unknown_late_usage_count: int

    def __post_init__(self) -> None:
        if self.attempt_id not in _ATTEMPT_IDS:
            raise ValueError("attempt_id is invalid")
        if self.grant_state not in {"ACTIVE", "REVOKING"}:
            raise ValueError("gateway observation state is invalid")
        for name in (
            "model_active_request_count",
            "oauth_active_request_count",
            "model_cancelled_inflight_request_count",
            "oauth_cancelled_inflight_request_count",
            "model_usage_event_count",
            "model_late_usage_count",
            "oauth_late_usage_count",
            "model_unknown_late_usage_count",
            "oauth_unknown_late_usage_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")


@dataclass(frozen=True)
class ClaudeGatewaySurfaceEvidence:
    gateway_kind: str
    attempt_id: str
    grant_transitions: tuple[str, ...]
    provider_request_count: int
    denied_request_count: int
    active_request_count_at_revoke: int
    cancelled_inflight_request_count: int
    usage_event_count: int
    late_usage_count: int
    unknown_late_usage_count: int
    active_request_count_at_seal: int
    streams_drained: bool
    sealed: bool

    def __post_init__(self) -> None:
        if self.gateway_kind not in {"model", "oauth"}:
            raise ValueError("gateway_kind is invalid")
        if self.attempt_id not in _ATTEMPT_IDS:
            raise ValueError("attempt_id is invalid")
        if self.grant_transitions != ("ACTIVE", "REVOKING", "REVOKED"):
            raise ValueError("gateway transitions are invalid")
        for name in (
            "provider_request_count",
            "denied_request_count",
            "active_request_count_at_revoke",
            "cancelled_inflight_request_count",
            "usage_event_count",
            "late_usage_count",
            "unknown_late_usage_count",
            "active_request_count_at_seal",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.active_request_count_at_seal != 0:
            raise ValueError("gateway must be quiescent at seal")
        if self.streams_drained is not True or self.sealed is not True:
            raise ValueError("gateway surface is not sealed")
        if self.late_usage_count > self.usage_event_count:
            raise ValueError("late usage exceeds total usage")
        if self.unknown_late_usage_count != 0:
            raise ValueError("unknown late usage must be zero")
        if self.gateway_kind == "oauth" and (
            self.usage_event_count != 0 or self.late_usage_count != 0
        ):
            raise ValueError("OAuth gateway cannot report model usage")


@dataclass(frozen=True)
class ClaudeGatewayAttemptEvidence:
    attempt_id: str
    agent_phase_timeout_seconds: int
    model: ClaudeGatewaySurfaceEvidence
    oauth: ClaudeGatewaySurfaceEvidence

    def __post_init__(self) -> None:
        if self.attempt_id not in _ATTEMPT_IDS:
            raise ValueError("attempt_id is invalid")
        if (
            type(self.agent_phase_timeout_seconds) is not int
            or not 1 <= self.agent_phase_timeout_seconds <= 7200
        ):
            raise ValueError("Agent timeout is invalid")
        if not isinstance(self.model, ClaudeGatewaySurfaceEvidence) or not isinstance(
            self.oauth,
            ClaudeGatewaySurfaceEvidence,
        ):
            raise TypeError("gateway surfaces are invalid")
        if self.model.gateway_kind != "model" or self.oauth.gateway_kind != "oauth":
            raise ValueError("gateway surface kinds changed")
        if self.model.attempt_id != self.attempt_id or self.oauth.attempt_id != self.attempt_id:
            raise ValueError("gateway surface identity changed")


_CLAUDE_GATEWAY_SERVER_SCRIPT = r"""
'use strict';
const http = require('http');
const https = require('https');
const net = require('net');

const modelPort = Number(process.env.CLAUDE_MODEL_GATEWAY_PORT);
const oauthPort = Number(process.env.CLAUDE_OAUTH_GATEWAY_PORT);
const controlPort = Number(process.env.CLAUDE_GATEWAY_CONTROL_PORT);
if (modelPort !== 8080 || oauthPort !== 8082 || controlPort !== 8090) process.exit(64);

const schemaVersion = 'agent-memory-lab.claude-declared-gateway/v1';
const modelUpstream = 'api.anthropic.com';
const oauthAuthority = 'platform.claude.com:443';
const modelRoutes = new Set(['POST /v1/messages', 'POST /v1/messages?beta=true']);
let grantState = 'NONE';
let currentAttempt = null;
let bootstrapOauthRequestCount = 0;
let bootstrapApiAnthropicDeniedCount = 0;
let bootstrapOtherDeniedCount = 0;
let bootstrapCancelledInflightRequestCount = 0;
let bootstrapGrantTransitions = [];
const attempts = new Map();
const activeContexts = new Set();

function validAttemptId(value) {
  return value === 'attempt-1' || value === 'attempt-2';
}

function newSurface(kind, attemptId) {
  return {
    gateway_kind: kind,
    attempt_id: attemptId,
    grant_transitions: [],
    provider_request_count: 0,
    denied_request_count: 0,
    active_request_count_at_revoke: 0,
    cancelled_inflight_request_count: 0,
    usage_event_count: 0,
    late_usage_count: 0,
    unknown_late_usage_count: 0,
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

function activeCount(kind, identity) {
  let count = 0;
  for (const context of activeContexts) {
    if (context.kind === kind && context.identity === identity) count += 1;
  }
  return count;
}

function denyHttp(kind, response, status) {
  if (currentAttempt !== null && attempts.has(currentAttempt)) {
    surfaceFor(kind, currentAttempt).denied_request_count += 1;
  }
  response.writeHead(status, {
    'connection': 'close',
    'content-length': '0',
    'x-agent-memory-lab-gateway-state': 'denied',
  });
  response.end();
}

function denySocket(kind, socket, status) {
  if (currentAttempt !== null && attempts.has(currentAttempt)) {
    surfaceFor(kind, currentAttempt).denied_request_count += 1;
  }
  if (socket.writable) {
    socket.end(
      'HTTP/1.1 ' + status + ' Denied\r\n' +
      'Connection: close\r\n' +
      'X-Agent-Memory-Lab-Gateway-State: denied\r\n' +
      'Content-Length: 0\r\n\r\n'
    );
  } else socket.destroy();
}

function addContext(kind, identity, record, downstream) {
  const context = {
    kind,
    identity,
    record,
    downstream,
    upstream: null,
    upstreamRequest: null,
    upstreamComplete: false,
    downstreamComplete: false,
    retired: false,
    sseBuffer: '',
    cancelled: false,
  };
  activeContexts.add(context);
  downstream.once('finish', () => markDownstreamComplete(context));
  downstream.once('close', () => markDownstreamComplete(context));
  return context;
}

function retire(context) {
  if (context.retired || !context.upstreamComplete || !context.downstreamComplete) return;
  context.retired = true;
  activeContexts.delete(context);
}

function markUpstreamComplete(context) {
  context.upstreamComplete = true;
  retire(context);
}

function markDownstreamComplete(context) {
  context.downstreamComplete = true;
  retire(context);
}

function filteredHeaders(headers) {
  const copy = {...headers};
  for (const name of [
    'host', 'connection', 'proxy-connection', 'keep-alive', 'transfer-encoding', 'upgrade',
  ]) delete copy[name];
  return copy;
}

function recordUsage(context, payload) {
  if (payload === null || typeof payload !== 'object' || Array.isArray(payload)) return;
  const directUsage = payload.usage;
  const messageUsage = payload.message && payload.message.usage;
  const usage = directUsage || messageUsage;
  if (usage === null || typeof usage !== 'object' || Array.isArray(usage)) return;
  context.record.usage_event_count += 1;
  if (grantState === 'REVOKING' && context.identity === currentAttempt) {
    context.record.late_usage_count += 1;
  }
}

function parseSse(context, chunk) {
  context.sseBuffer += chunk.toString('utf8');
  while (true) {
    const boundary = context.sseBuffer.indexOf('\n\n');
    if (boundary < 0) return;
    const event = context.sseBuffer.slice(0, boundary);
    context.sseBuffer = context.sseBuffer.slice(boundary + 2);
    for (const line of event.split('\n')) {
      if (!line.startsWith('data: ')) continue;
      try { recordUsage(context, JSON.parse(line.slice(6))); } catch (_error) {}
    }
  }
}

function providerTimeoutMilliseconds() {
  if (currentAttempt === null) return 900000;
  const seconds = pairFor(currentAttempt).agent_phase_timeout_seconds;
  if (!Number.isInteger(seconds) || seconds < 1 || seconds > 7200) throw new Error();
  return seconds * 1000;
}

const modelServer = http.createServer((request, response) => {
  if (grantState !== 'ACTIVE' || currentAttempt === null) {
    denyHttp('model', response, 503);
    return;
  }
  if (!modelRoutes.has(request.method + ' ' + request.url)) {
    denyHttp('model', response, 403);
    return;
  }
  const record = surfaceFor('model', currentAttempt);
  record.provider_request_count += 1;
  const context = addContext('model', currentAttempt, record, response);
  const upstreamRequest = https.request({
    hostname: modelUpstream,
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
      parseSse(context, chunk);
      if (!response.destroyed && response.writable) response.write(chunk);
    });
    upstream.once('end', () => {
      if (!response.destroyed && response.writable) response.end();
      markUpstreamComplete(context);
    });
    upstream.once('close', () => markUpstreamComplete(context));
  });
  context.upstreamRequest = upstreamRequest;
  upstreamRequest.setTimeout(providerTimeoutMilliseconds(), () => upstreamRequest.destroy());
  upstreamRequest.on('error', () => {
    if (!response.headersSent) {
      response.writeHead(502, {
        'connection': 'close',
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

function recordBootstrapDeniedAuthority(authority) {
  if (grantState !== 'BOOTSTRAP') return;
  if (authority === 'api.anthropic.com:443') {
    bootstrapApiAnthropicDeniedCount += 1;
  } else {
    bootstrapOtherDeniedCount += 1;
  }
}

const oauthServer = http.createServer((request, response) => {
  recordBootstrapDeniedAuthority(request.headers.host || '');
  denyHttp('oauth', response, 405);
});

oauthServer.on('connect', (request, downstream, head) => {
  const bootstrap = grantState === 'BOOTSTRAP';
  const attempt = grantState === 'ACTIVE' && currentAttempt !== null;
  if (!bootstrap && !attempt) {
    denySocket('oauth', downstream, 503);
    return;
  }
  if (request.url !== oauthAuthority) {
    if (bootstrap) recordBootstrapDeniedAuthority(request.url);
    denySocket('oauth', downstream, 403);
    return;
  }
  const identity = bootstrap ? 'bootstrap' : currentAttempt;
  const record = bootstrap ? null : surfaceFor('oauth', currentAttempt);
  if (bootstrap) bootstrapOauthRequestCount += 1;
  else record.provider_request_count += 1;
  const context = addContext('oauth', identity, record, downstream);
  const upstream = net.connect(443, 'platform.claude.com', () => {
    downstream.write(
      'HTTP/1.1 200 Connection Established\r\n' +
      'X-Agent-Memory-Lab-Gateway-State: routed\r\n\r\n'
    );
    if (head.length > 0) upstream.write(head);
    downstream.pipe(upstream);
    upstream.pipe(downstream);
  });
  context.upstream = upstream;
  upstream.setTimeout(providerTimeoutMilliseconds(), () => upstream.destroy());
  upstream.once('close', () => {
    if (!downstream.destroyed) downstream.destroy();
    markUpstreamComplete(context);
  });
  upstream.on('error', () => {
    if (!downstream.destroyed) downstream.destroy();
    markUpstreamComplete(context);
  });
  downstream.once('close', () => upstream.destroy());
});

oauthServer.on('clientError', (_error, socket) => {
  recordBootstrapDeniedAuthority('');
  denySocket('oauth', socket, 400);
});

function cancelContext(context) {
  if (context.cancelled) return;
  context.cancelled = true;
  if (context.record !== null) context.record.cancelled_inflight_request_count += 1;
  else if (context.identity === 'bootstrap') bootstrapCancelledInflightRequestCount += 1;
  if (!context.downstream.destroyed) context.downstream.destroy();
  if (context.upstream !== null && !context.upstream.destroyed) context.upstream.destroy();
  if (context.upstreamRequest !== null) context.upstreamRequest.destroy();
}

function terminalPair(attemptId) {
  const pair = pairFor(attemptId);
  return {
    schema_version: schemaVersion,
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

    if (command === 'bootstrap_open') {
      if (Object.keys(payload).join(',') !== 'command' || grantState !== 'NONE') {
        response.writeHead(409); response.end(); return;
      }
      bootstrapOauthRequestCount = 0;
      bootstrapApiAnthropicDeniedCount = 0;
      bootstrapOtherDeniedCount = 0;
      bootstrapCancelledInflightRequestCount = 0;
      bootstrapGrantTransitions = ['BOOTSTRAP'];
      grantState = 'BOOTSTRAP';
      response.end(JSON.stringify({grant_state: grantState}));
      return;
    }
    if (command === 'bootstrap_close') {
      if (Object.keys(payload).join(',') !== 'command' || grantState !== 'BOOTSTRAP') {
        response.writeHead(409); response.end(); return;
      }
      const active = activeCount('oauth', 'bootstrap');
      if (active !== 0 || bootstrapOauthRequestCount < 1) {
        response.writeHead(409); response.end(); return;
      }
      grantState = 'NONE';
      response.end(JSON.stringify({
        grant_state: grantState,
        subscription_login_oauth_request_count: bootstrapOauthRequestCount,
        api_anthropic_denied_count: bootstrapApiAnthropicDeniedCount,
        other_denied_count: bootstrapOtherDeniedCount,
        active_request_count_at_close: active,
      }));
      return;
    }
    if (command === 'bootstrap_abort') {
      if (
        Object.keys(payload).join(',') !== 'command' ||
        (grantState !== 'BOOTSTRAP' && grantState !== 'BOOTSTRAP_REVOKING')
      ) {
        response.writeHead(409); response.end(); return;
      }
      if (grantState === 'BOOTSTRAP') {
        grantState = 'BOOTSTRAP_REVOKING';
        bootstrapGrantTransitions.push('BOOTSTRAP_REVOKING');
      }
      for (const context of Array.from(activeContexts)) {
        if (context.identity === 'bootstrap') cancelContext(context);
      }
      const active = activeCount('oauth', 'bootstrap');
      if (active !== 0) {
        response.writeHead(409); response.end(); return;
      }
      grantState = 'NONE';
      bootstrapGrantTransitions.push('NONE');
      response.end(JSON.stringify({
        grant_state: grantState,
        grant_transitions: [...bootstrapGrantTransitions],
        cancelled_inflight_request_count: bootstrapCancelledInflightRequestCount,
        active_request_count_at_abort: active,
        subscription_login_oauth_request_count: bootstrapOauthRequestCount,
        api_anthropic_denied_count: bootstrapApiAnthropicDeniedCount,
        other_denied_count: bootstrapOtherDeniedCount,
      }));
      return;
    }

    const attemptId = payload.attempt_id;
    if (!validAttemptId(attemptId)) { response.writeHead(409); response.end(); return; }
    if (command === 'activate') {
      if (
        Object.keys(payload).sort().join(',') !==
          'agent_phase_timeout_seconds,attempt_id,command' ||
        !Number.isInteger(payload.agent_phase_timeout_seconds) ||
        payload.agent_phase_timeout_seconds < 1 || payload.agent_phase_timeout_seconds > 7200 ||
        (grantState !== 'NONE' && grantState !== 'REVOKED') || attempts.has(attemptId)
      ) {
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
    if (Object.keys(payload).sort().join(',') !== 'attempt_id,command' ||
        attemptId !== currentAttempt) {
      response.writeHead(409); response.end(); return;
    }
    const pair = pairFor(attemptId);
    if (command === 'observe') {
      response.end(JSON.stringify({
        attempt_id: attemptId,
        grant_state: grantState,
        model_active_request_count: activeCount('model', attemptId),
        oauth_active_request_count: activeCount('oauth', attemptId),
        model_cancelled_inflight_request_count:
          pair.model.cancelled_inflight_request_count,
        oauth_cancelled_inflight_request_count:
          pair.oauth.cancelled_inflight_request_count,
        model_usage_event_count: pair.model.usage_event_count,
        model_late_usage_count: pair.model.late_usage_count,
        oauth_late_usage_count: pair.oauth.late_usage_count,
        model_unknown_late_usage_count: pair.model.unknown_late_usage_count,
        oauth_unknown_late_usage_count: pair.oauth.unknown_late_usage_count,
      }));
      return;
    }
    if (command === 'begin_revoke') {
      if (grantState !== 'ACTIVE') { response.writeHead(409); response.end(); return; }
      grantState = 'REVOKING';
      pair.model.grant_transitions.push('REVOKING');
      pair.oauth.grant_transitions.push('REVOKING');
      pair.model.active_request_count_at_revoke = activeCount('model', attemptId);
      pair.oauth.active_request_count_at_revoke = activeCount('oauth', attemptId);
      response.end(JSON.stringify({attempt_id: attemptId, grant_state: grantState}));
      return;
    }
    if (command === 'cancel') {
      if (grantState !== 'REVOKING') { response.writeHead(409); response.end(); return; }
      for (const context of Array.from(activeContexts)) {
        if (context.identity === attemptId) cancelContext(context);
      }
      response.end(JSON.stringify({
        attempt_id: attemptId,
        grant_state: grantState,
        model_cancelled_inflight_request_count:
          pair.model.cancelled_inflight_request_count,
        oauth_cancelled_inflight_request_count:
          pair.oauth.cancelled_inflight_request_count,
      }));
      return;
    }
    if (command === 'seal') {
      const modelActive = activeCount('model', attemptId);
      const oauthActive = activeCount('oauth', attemptId);
      if (grantState !== 'REVOKING' || modelActive !== 0 || oauthActive !== 0) {
        response.writeHead(409); response.end(); return;
      }
      pair.model.active_request_count_at_seal = modelActive;
      pair.oauth.active_request_count_at_seal = oauthActive;
      pair.model.streams_drained = true;
      pair.oauth.streams_drained = true;
      pair.model.sealed = true;
      pair.oauth.sealed = true;
      response.end(JSON.stringify({
        attempt_id: attemptId,
        grant_state: grantState,
        model_sealed: true,
        oauth_sealed: true,
      }));
      return;
    }
    if (command === 'finish_revoke') {
      if (grantState !== 'REVOKING' || !pair.model.sealed || !pair.oauth.sealed) {
        response.writeHead(409); response.end(); return;
      }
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
""".strip()


_CONTROL_CLIENT_SCRIPT = r"""
'use strict';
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
  let size = 0;
  response.on('data', chunk => {
    size += chunk.length;
    if (size > 1024 * 1024) request.destroy();
    else chunks.push(chunk);
  });
  response.on('end', () => {
    if (response.statusCode !== 200) process.exit(2);
    process.stdout.write(Buffer.concat(chunks));
  });
});
request.setTimeout(20000, () => request.destroy());
request.on('error', () => process.exit(3));
request.end(payload);
""".strip()


_CONTROL_READY_SCRIPT = r"""
'use strict';
const net = require('net');
const socket = net.connect(8090, '127.0.0.1');
socket.setTimeout(1000, () => socket.destroy());
socket.on('connect', () => {
  socket.destroy();
  process.stdout.write('{"ready":true}');
});
socket.on('error', () => process.exit(2));
""".strip()


def build_claude_gateway_container_create_arguments(
    *,
    container_name: str,
    image_content_id: str,
    egress_network_name: str,
) -> tuple[str, ...]:
    """Build one owned deployment containing both atomically controlled surfaces."""

    _require_safe_name(container_name, label="container_name")
    _require_safe_name(egress_network_name, label="egress_network_name")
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
        "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700",
        "--user",
        "10001:10001",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "96",
        "--memory",
        "256m",
        "--cpus",
        "1",
        "--log-driver",
        "none",
        "--network",
        egress_network_name,
        "--env",
        f"CLAUDE_MODEL_GATEWAY_PORT={CLAUDE_MODEL_GATEWAY_PORT}",
        "--env",
        f"CLAUDE_OAUTH_GATEWAY_PORT={CLAUDE_OAUTH_GATEWAY_PORT}",
        "--env",
        f"CLAUDE_GATEWAY_CONTROL_PORT={CLAUDE_GATEWAY_CONTROL_PORT}",
        image_content_id,
        "node",
        "-e",
        _CLAUDE_GATEWAY_SERVER_SCRIPT,
    )


def build_claude_gateway_internal_connect_arguments(
    *,
    internal_network_name: str,
    gateway_container_name: str,
    model_gateway_name: str,
    oauth_gateway_name: str,
) -> tuple[str, ...]:
    """Attach the deployment under two distinct declared aliases."""

    for value, label in (
        (internal_network_name, "internal_network_name"),
        (gateway_container_name, "gateway_container_name"),
        (model_gateway_name, "model_gateway_name"),
        (oauth_gateway_name, "oauth_gateway_name"),
    ):
        _require_safe_name(value, label=label)
    if model_gateway_name == oauth_gateway_name:
        raise ValueError("model and OAuth gateway names must be distinct")
    return (
        "network",
        "connect",
        "--alias",
        model_gateway_name,
        "--alias",
        oauth_gateway_name,
        internal_network_name,
        gateway_container_name,
    )


def build_claude_gateway_control_arguments(
    *,
    gateway_container_name: str,
    command: str,
    attempt_id: str | None = None,
    agent_phase_timeout_seconds: int | None = None,
) -> tuple[str, ...]:
    """Build a container-local call from a closed control vocabulary."""

    _require_safe_name(gateway_container_name, label="gateway_container_name")
    if command not in _CONTROL_COMMANDS:
        raise ValueError("Claude gateway control command is unsupported")
    bootstrap_command = command in {"bootstrap_open", "bootstrap_close", "bootstrap_abort"}
    if bootstrap_command:
        if attempt_id is not None or agent_phase_timeout_seconds is not None:
            raise ValueError("bootstrap controls cannot carry Attempt fields")
        body: dict[str, object] = {"command": command}
    else:
        if attempt_id not in _ATTEMPT_IDS:
            raise ValueError("attempt_id is unsupported")
        body = {"attempt_id": attempt_id, "command": command}
        if command == "activate":
            if (
                type(agent_phase_timeout_seconds) is not int
                or not 1 <= agent_phase_timeout_seconds <= 7200
            ):
                raise ValueError("Agent timeout must be an integer between 1 and 7200")
            body["agent_phase_timeout_seconds"] = agent_phase_timeout_seconds
        elif agent_phase_timeout_seconds is not None:
            raise ValueError("Agent timeout is only valid for activate")
    payload = json.dumps(body, separators=(",", ":"), sort_keys=True)
    return (
        "exec",
        gateway_container_name,
        "node",
        "-e",
        _CONTROL_CLIENT_SCRIPT,
        payload,
    )


def wait_for_claude_gateway_ready(
    docker: IsolatedDockerClient,
    *,
    gateway_container_name: str,
) -> None:
    """Wait for the container-local control socket without changing grant state."""

    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    _require_safe_name(gateway_container_name, label="gateway_container_name")
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        completed = docker.run(
            "exec",
            gateway_container_name,
            "node",
            "-e",
            _CONTROL_READY_SCRIPT,
            check=False,
        )
        if (
            completed.returncode == 0
            and completed.stdout == '{"ready":true}'
            and completed.stderr == ""
        ):
            return
        time.sleep(0.05)
    raise RuntimeError("Claude gateway control plane did not become ready")


def parse_claude_gateway_bootstrap_evidence(output: str) -> ClaudeGatewayBootstrapEvidence:
    payload = _parse_exact_object(
        output,
        {
            "grant_state",
            "subscription_login_oauth_request_count",
            "api_anthropic_denied_count",
            "other_denied_count",
            "active_request_count_at_close",
        },
    )
    if payload["grant_state"] != "NONE":
        raise ValueError("Claude gateway bootstrap evidence is invalid")
    try:
        return ClaudeGatewayBootstrapEvidence(
            subscription_login_oauth_request_count=payload[
                "subscription_login_oauth_request_count"
            ],
            api_anthropic_denied_count=payload["api_anthropic_denied_count"],
            other_denied_count=payload["other_denied_count"],
            active_request_count_at_close=payload["active_request_count_at_close"],
        )
    except (TypeError, ValueError):
        raise ValueError("Claude gateway bootstrap evidence is invalid") from None


def parse_claude_gateway_bootstrap_abort_evidence(
    output: str,
) -> ClaudeGatewayBootstrapAbortEvidence:
    payload = _parse_exact_object(
        output,
        {
            "grant_state",
            "grant_transitions",
            "cancelled_inflight_request_count",
            "active_request_count_at_abort",
            "subscription_login_oauth_request_count",
            "api_anthropic_denied_count",
            "other_denied_count",
        },
    )
    if payload["grant_state"] != "NONE" or not isinstance(payload["grant_transitions"], list):
        raise ValueError("Claude gateway bootstrap abort evidence is invalid")
    try:
        return ClaudeGatewayBootstrapAbortEvidence(
            grant_transitions=tuple(payload["grant_transitions"]),
            cancelled_inflight_request_count=payload["cancelled_inflight_request_count"],
            active_request_count_at_abort=payload["active_request_count_at_abort"],
            subscription_login_oauth_request_count=payload[
                "subscription_login_oauth_request_count"
            ],
            api_anthropic_denied_count=payload["api_anthropic_denied_count"],
            other_denied_count=payload["other_denied_count"],
        )
    except (TypeError, ValueError):
        raise ValueError("Claude gateway bootstrap abort evidence is invalid") from None


def parse_claude_gateway_observation(output: str) -> ClaudeGatewayObservation:
    keys = {
        "attempt_id",
        "grant_state",
        "model_active_request_count",
        "oauth_active_request_count",
        "model_cancelled_inflight_request_count",
        "oauth_cancelled_inflight_request_count",
        "model_usage_event_count",
        "model_late_usage_count",
        "oauth_late_usage_count",
        "model_unknown_late_usage_count",
        "oauth_unknown_late_usage_count",
    }
    payload = _parse_exact_object(output, keys)
    try:
        return ClaudeGatewayObservation(**payload)
    except (TypeError, ValueError):
        raise ValueError("Claude gateway observation is invalid") from None


def parse_claude_gateway_attempt_evidence(output: str) -> ClaudeGatewayAttemptEvidence:
    payload = _parse_exact_object(
        output,
        {
            "schema_version",
            "attempt_id",
            "agent_phase_timeout_seconds",
            "grant_state",
            "grant_transitions",
            "model",
            "oauth",
        },
    )
    attempt_id = payload["attempt_id"]
    transitions = payload["grant_transitions"]
    if (
        payload["schema_version"] != CLAUDE_GATEWAY_SCHEMA_VERSION
        or attempt_id not in _ATTEMPT_IDS
        or payload["grant_state"] != "REVOKED"
        or transitions != ["ACTIVE", "REVOKING", "REVOKED"]
    ):
        raise ValueError("Claude gateway terminal evidence is invalid")
    model = _parse_surface(payload["model"], kind="model", attempt_id=attempt_id)
    oauth = _parse_surface(payload["oauth"], kind="oauth", attempt_id=attempt_id)
    if model.grant_transitions != oauth.grant_transitions:
        raise ValueError("Claude gateway terminal evidence is invalid")
    try:
        return ClaudeGatewayAttemptEvidence(
            attempt_id=attempt_id,
            agent_phase_timeout_seconds=payload["agent_phase_timeout_seconds"],
            model=model,
            oauth=oauth,
        )
    except (TypeError, ValueError):
        raise ValueError("Claude gateway terminal evidence is invalid") from None


def _parse_surface(value: Any, *, kind: str, attempt_id: str) -> ClaudeGatewaySurfaceEvidence:
    keys = {
        "gateway_kind",
        "attempt_id",
        "grant_transitions",
        "provider_request_count",
        "denied_request_count",
        "active_request_count_at_revoke",
        "cancelled_inflight_request_count",
        "usage_event_count",
        "late_usage_count",
        "unknown_late_usage_count",
        "active_request_count_at_seal",
        "streams_drained",
        "sealed",
    }
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("Claude gateway surface evidence is invalid")
    converted = dict(value)
    transitions = converted.get("grant_transitions")
    if type(transitions) is not list:
        raise ValueError("Claude gateway surface evidence is invalid")
    converted["grant_transitions"] = tuple(transitions)
    if converted.get("gateway_kind") != kind or converted.get("attempt_id") != attempt_id:
        raise ValueError("Claude gateway surface evidence is invalid")
    try:
        return ClaudeGatewaySurfaceEvidence(**converted)
    except (TypeError, ValueError):
        raise ValueError("Claude gateway surface evidence is invalid") from None


def _parse_exact_object(output: str, keys: set[str]) -> dict[str, Any]:
    if type(output) is not str or len(output.encode("utf-8")) > 1024 * 1024:
        raise ValueError("Claude gateway control evidence is invalid")
    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        raise ValueError("Claude gateway control evidence is invalid") from None
    if not isinstance(payload, dict) or set(payload) != keys:
        raise ValueError("Claude gateway control evidence is invalid")
    return payload


def _require_safe_name(value: str, *, label: str) -> None:
    if type(value) is not str or _SAFE_DOCKER_NAME.fullmatch(value) is None:
        raise ValueError(f"{label} must be one safe Docker name")


def _require_image_content_id(value: str) -> None:
    if type(value) is not str or _IMAGE_CONTENT_ID.fullmatch(value) is None:
        raise ValueError("image_content_id must be one immutable sha256 content id")
