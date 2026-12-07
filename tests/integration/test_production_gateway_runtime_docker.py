from __future__ import annotations

import hashlib
import json
import selectors
import subprocess
import uuid
from contextlib import suppress
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
from agent_memory_lab.model_gateway import (
    FixedWindowRatePolicy,
    GatewaySidecarProgram,
    ModelRuntimeDeclaration,
    ModelUsageDelta,
    OAuthBootstrapGatewayPolicy,
    ProductionDeclaredGatewayRuntime,
    RateWindowOrigin,
    build_declared_gateway_bundle,
    build_subscription_attempt_gateway_policy,
)
from agent_memory_lab.models.experiment import ModelRequestParameter

PINNED_NODE_IMAGE = (
    "agent-memory-lab-provider-cli-feasibility@sha256:"
    "adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc"
)

_FIXTURE_SERVER = r"""
const http = require('http');

const schema = 'agent-memory-lab.declared-gateway-control/v2';
const taskId = process.env.AML_CODING_TASK_ID;
const gatewayIdentityId = process.env.AML_GATEWAY_IDENTITY_ID;
if (
  process.env.AML_MODEL_PORT !== '8080' ||
  process.env.AML_OAUTH_PORT !== '8082' ||
  process.env.AML_CONTROL_PORT !== '8090' ||
  process.env.AML_CONTROL_BIND_HOST !== '127.0.0.1' ||
  process.env.AML_RAW_PERSISTENCE_DISABLED !== '1'
) process.exit(90);

let state = 'none';
let binding = null;
let modelRuntime = null;
let attemptPolicy = null;
let attemptPolicySha256 = null;
let bootstrapState = 'none';
let bootstrapBinding = null;
let bootstrapPolicySha256 = null;
let bootstrapCompleted = false;
let currentSegment = null;
let nextModelRequestId = 1;
const activeModelRequests = new Map();

function openSegment(exactBinding, exactModelRuntime) {
  return {
    binding: exactBinding,
    modelRuntime: exactModelRuntime,
    modelUsage: {
      input_tokens: 0,
      output_tokens: 0,
      cache_read_input_tokens: 0,
      cache_creation_input_tokens: 0,
    },
    modelProviderRequestCount: 0,
    oauthProviderRequestCount: 0,
    modelDeniedRequestCount: 0,
    oauthDeniedRequestCount: 0,
    modelCancellationInitiatedRequestCount: 0,
    oauthCancellationInitiatedRequestCount: 0,
    modelCancelledInflightRequestCount: 0,
    oauthCancelledInflightRequestCount: 0,
    lateModelUsageEventCount: 0,
    unknownLateUsageEventCount: 0,
    modelUsageEventCount: 0,
    activeModelRequestCount: 0,
    activeOauthRequestCount: 0,
  };
}

function finishModelRequest(record) {
  if (record.closed) return;
  record.closed = true;
  record.segment.activeModelRequestCount -= 1;
  activeModelRequests.delete(record.requestId);
}

function recordLateModelUsage(record) {
  if (state !== 'revoking' || record.segment.binding === null) {
    record.segment.unknownLateUsageEventCount += 1;
    return;
  }
  record.segment.modelUsage.input_tokens += 7;
  record.segment.modelUsage.output_tokens += 3;
  record.segment.lateModelUsageEventCount += 1;
  record.segment.modelUsageEventCount += 1;
}

function exactKeys(value, keys) {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
  return Object.keys(value).sort().join(',') === [...keys].sort().join(',');
}

function send(response, payload) {
  const body = JSON.stringify(payload);
  response.writeHead(200, {
    'content-type': 'application/json',
    'content-length': Buffer.byteLength(body),
    'connection': 'close',
  });
  response.end(body);
}

function reject(response, status = 409) {
  response.writeHead(status, {'content-length': '0', 'connection': 'close'});
  response.end();
}

function sameBinding(value) {
  return binding !== null && JSON.stringify(value) === JSON.stringify(binding);
}

function sameBootstrapBinding(value) {
  return bootstrapBinding !== null &&
    JSON.stringify(value) === JSON.stringify(bootstrapBinding);
}

function surfacePolicyEvidence(surface, policy, providerCount, deniedCount) {
  const receivedCount = providerCount + deniedCount;
  const declaredRoutes = policy.allowed_routes.map((route, index) => ({
    route,
    received_request_count: index === policy.allowed_routes.length - 1 ? receivedCount : 0,
    provider_request_count: index === policy.allowed_routes.length - 1 ? providerCount : 0,
    denied_request_count: index === policy.allowed_routes.length - 1 ? deniedCount : 0,
  }));
  return {
    surface,
    declared_routes: declaredRoutes,
    denials: deniedCount === 0 ? [] : [{
      category: 'grant_not_active',
      declared_route: declaredRoutes[declaredRoutes.length - 1].route,
      response_status_code: 403,
      count: deniedCount,
    }],
    status_counts: [
      ...(providerCount === 0 ? [] : [{status_code: 200, count: providerCount}]),
      ...(deniedCount === 0 ? [] : [{status_code: 403, count: deniedCount}]),
    ],
    requests_without_status_count: 0,
    received_request_count: receivedCount,
    provider_request_count: providerCount,
    denied_request_count: deniedCount,
    maximum_observed_concurrent_provider_requests: providerCount === 0 ? 0 : 1,
    maximum_observed_provider_requests_in_rate_window: providerCount,
    active_request_count_at_seal: 0,
    provider_429_response_count: 0,
    latency: {
      observed_request_count: receivedCount,
      minimum_milliseconds: receivedCount === 0 ? 0 : 1,
      maximum_milliseconds: receivedCount === 0 ? 0 : 1,
      total_milliseconds: receivedCount,
    },
    request_limit_verdict: 'within_declared_policy',
    concurrency_limit_verdict: 'within_declared_policy',
    rate_limit_verdict: 'within_declared_policy',
    monetary_budget_verdict: 'authorized_unlimited',
    token_budget_verdict: 'authorized_unlimited',
    raw_headers_persisted: false,
    raw_bodies_persisted: false,
    raw_authorization_material_persisted: false,
  };
}

const model = http.createServer((request, response) => {
  if (state !== 'active') {
    if (currentSegment !== null) currentSegment.modelDeniedRequestCount += 1;
    response.writeHead(403, {
      'content-length': '0',
      'x-agent-memory-lab-gateway-state': 'denied',
      'connection': 'close',
    });
    response.end();
    return;
  }
  if (request.url === '/fixture/delayed-stream') {
    const requestId = `model-request-${nextModelRequestId++}`;
    const record = {
      requestId,
      segment: currentSegment,
      response,
      closed: false,
    };
    currentSegment.modelProviderRequestCount += 1;
    currentSegment.activeModelRequestCount += 1;
    activeModelRequests.set(requestId, record);
    response.on('close', () => finishModelRequest(record));
    response.writeHead(200, {
      'content-type': 'text/plain',
      'x-agent-memory-lab-fixture': 'delayed-stream',
      'connection': 'close',
    });
    response.write('stream-open\n');
    request.resume();
    return;
  }
  response.writeHead(503, {
    'content-length': '0',
    'x-agent-memory-lab-fixture': 'credential-free-no-provider',
    'connection': 'close',
  });
  response.end();
});

const oauth = http.createServer((request, response) => {
  response.writeHead(405, {'content-length': '0', 'connection': 'close'});
  response.end();
});
oauth.on('connect', (request, socket) => {
  if (state !== 'active') {
    socket.end(
      'HTTP/1.1 403 Forbidden\r\n' +
      'x-agent-memory-lab-gateway-state: denied\r\n' +
      'content-length: 0\r\n\r\n'
    );
    return;
  }
  socket.end(
    'HTTP/1.1 503 Service Unavailable\r\n' +
    'x-agent-memory-lab-fixture: credential-free-no-provider\r\n' +
    'content-length: 0\r\n\r\n'
  );
});

const control = http.createServer((request, response) => {
  if (
    request.socket.remoteAddress !== '127.0.0.1' &&
    request.socket.remoteAddress !== '::ffff:127.0.0.1'
  ) {
    reject(response, 403);
    return;
  }
  let size = 0;
  const chunks = [];
  request.on('data', chunk => {
    size += chunk.length;
    if (size > 65536) request.destroy();
    else chunks.push(chunk);
  });
  request.on('end', () => {
    let payload;
    try { payload = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
    catch (_error) { reject(response, 400); return; }
    if (payload.schema_version !== schema) { reject(response, 400); return; }
    const command = payload.command;
    if (command === 'ready') {
      if (!exactKeys(payload, [
        'schema_version', 'command', 'coding_task_id', 'gateway_identity_id',
      ]) || payload.coding_task_id !== taskId ||
          payload.gateway_identity_id !== gatewayIdentityId) {
        reject(response); return;
      }
      send(response, {
        schema_version: schema,
        command,
        coding_task_id: taskId,
        gateway_identity_id: gatewayIdentityId,
        model_port: 8080,
        oauth_port: 8082,
        control_port: 8090,
        control_bind_host: '127.0.0.1',
        raw_request_or_response_bodies_persisted: false,
        raw_authorization_material_persisted: false,
      });
      return;
    }
    if (command === 'bootstrap_open') {
      if (!exactKeys(payload, [
        'schema_version', 'command', 'binding', 'oauth_bootstrap_policy',
        'oauth_bootstrap_policy_sha256',
      ]) || bootstrapState !== 'none' || bootstrapCompleted || state !== 'none') {
        reject(response); return;
      }
      bootstrapBinding = payload.binding;
      bootstrapPolicySha256 = payload.oauth_bootstrap_policy_sha256;
      bootstrapState = 'bootstrap';
      send(response, {
        schema_version: schema,
        command,
        binding: bootstrapBinding,
        oauth_bootstrap_policy_sha256: bootstrapPolicySha256,
        state: bootstrapState,
        oauth_surface_available: true,
        model_surface_available: false,
        raw_authorization_material_persisted: false,
      });
      return;
    }
    if (command === 'bootstrap_begin_revoke') {
      if (!exactKeys(payload, ['schema_version', 'command', 'binding']) ||
          bootstrapState !== 'bootstrap' || !sameBootstrapBinding(payload.binding)) {
        reject(response); return;
      }
      bootstrapState = 'bootstrap_revoking';
      send(response, {
        schema_version: schema,
        command,
        binding: bootstrapBinding,
        state: bootstrapState,
        oauth_new_requests_rejected: true,
        model_surface_available: false,
        oauth_active_request_count_at_revoke: 0,
        oauth_cancellation_initiated_request_count: 0,
      });
      return;
    }
    if (command === 'bootstrap_cancel_inflight') {
      if (!exactKeys(payload, ['schema_version', 'command', 'binding']) ||
          bootstrapState !== 'bootstrap_revoking' || !sameBootstrapBinding(payload.binding)) {
        reject(response); return;
      }
      send(response, {
        schema_version: schema,
        command,
        binding: bootstrapBinding,
        oauth_cancelled_request_count: 0,
        cancellation_complete: true,
      });
      return;
    }
    if (command === 'bootstrap_drain_streams') {
      if (!exactKeys(payload, ['schema_version', 'command', 'binding']) ||
          bootstrapState !== 'bootstrap_revoking' || !sameBootstrapBinding(payload.binding)) {
        reject(response); return;
      }
      send(response, {
        schema_version: schema,
        command,
        binding: bootstrapBinding,
        oauth_streams_drained: true,
      });
      return;
    }
    if (command === 'bootstrap_observe_quiescence') {
      if (!exactKeys(payload, ['schema_version', 'command', 'binding']) ||
          bootstrapState !== 'bootstrap_revoking' || !sameBootstrapBinding(payload.binding)) {
        reject(response); return;
      }
      send(response, {
        schema_version: schema,
        command,
        binding: bootstrapBinding,
        oauth_active_request_count: 0,
      });
      return;
    }
    if (command === 'bootstrap_seal') {
      if (!exactKeys(payload, ['schema_version', 'command', 'binding']) ||
          bootstrapState !== 'bootstrap_revoking' || !sameBootstrapBinding(payload.binding)) {
        reject(response); return;
      }
      send(response, {
        schema_version: schema,
        command,
        binding: bootstrapBinding,
        oauth_bootstrap_policy_sha256: bootstrapPolicySha256,
        state_transitions: ['bootstrap', 'bootstrap_revoking', 'none'],
        oauth_received_request_count: 0,
        oauth_provider_request_count: 0,
        oauth_denied_request_count: 0,
        oauth_request_limit_denied_count: 0,
        oauth_concurrency_limit_denied_count: 0,
        oauth_rate_limit_denied_count: 0,
        maximum_observed_concurrent_oauth_provider_requests: 0,
        maximum_observed_oauth_provider_requests_in_rate_window: 0,
        request_limit_verdict: 'within_declared_policy',
        concurrency_limit_verdict: 'within_declared_policy',
        rate_limit_verdict: 'within_declared_policy',
        model_provider_request_count: 0,
        raw_headers_or_bodies_persisted: false,
        raw_authorization_material_persisted: false,
      });
      bootstrapState = 'none';
      bootstrapCompleted = true;
      return;
    }
    if (command === 'activate') {
      if (!exactKeys(payload, [
        'schema_version', 'command', 'binding', 'model_runtime',
        'attempt_gateway_policy', 'attempt_gateway_policy_sha256',
        'agent_phase_timeout_seconds',
      ]) || !bootstrapCompleted || (state !== 'none' && state !== 'revoked')) {
        reject(response); return;
      }
      if (
        payload.binding.coding_task_id !== taskId ||
        payload.binding.gateway_identity_id !== gatewayIdentityId ||
        !Number.isInteger(payload.agent_phase_timeout_seconds) ||
        payload.agent_phase_timeout_seconds < 1 ||
        payload.agent_phase_timeout_seconds > 7200
      ) { reject(response); return; }
      binding = payload.binding;
      modelRuntime = payload.model_runtime;
      attemptPolicy = payload.attempt_gateway_policy;
      attemptPolicySha256 = payload.attempt_gateway_policy_sha256;
      currentSegment = openSegment(binding, modelRuntime);
      state = 'active';
      send(response, {
        schema_version: schema,
        command,
        binding,
        model_runtime: modelRuntime,
        attempt_gateway_policy_sha256: attemptPolicySha256,
        model_grant_state: state,
        oauth_grant_state: state,
        surfaces_activated_atomically: true,
        policy_activated_atomically: true,
        raw_request_or_response_bodies_persisted: false,
        raw_authorization_material_persisted: false,
      });
      return;
    }
    if (command === 'enter_finalization') {
      if (!exactKeys(payload, [
        'schema_version', 'command', 'coding_task_id', 'gateway_identity_id',
      ]) || state !== 'revoked' || payload.coding_task_id !== taskId ||
          payload.gateway_identity_id !== gatewayIdentityId) {
        reject(response); return;
      }
      state = 'finalization';
      send(response, {
        schema_version: schema,
        command,
        coding_task_id: taskId,
        gateway_identity_id: gatewayIdentityId,
        attempt_grant_created: false,
        model_gateway_available: false,
        external_network_available: false,
        model_usage: {
          input_tokens: 0,
          output_tokens: 0,
          cache_read_input_tokens: 0,
          cache_creation_input_tokens: 0,
        },
      });
      return;
    }
    if (!exactKeys(payload, ['schema_version', 'command', 'binding']) &&
        !(command === 'seal_usage' && exactKeys(payload, [
          'schema_version', 'command', 'binding', 'model_runtime',
          'attempt_gateway_policy_sha256',
        ]))) {
      reject(response, 400); return;
    }
    if (!sameBinding(payload.binding)) { reject(response); return; }
    if (command === 'begin_revoke') {
      if (state !== 'active') { reject(response); return; }
      const activeRequests = [...activeModelRequests.values()].filter(
        record => record.segment === currentSegment && !record.closed
      );
      const modelActiveRequestCountAtRevoke = currentSegment.activeModelRequestCount;
      const oauthActiveRequestCountAtRevoke = currentSegment.activeOauthRequestCount;
      state = 'revoking';
      currentSegment.modelCancellationInitiatedRequestCount = activeRequests.length;
      for (const record of activeRequests) {
        recordLateModelUsage(record);
        record.response.destroy();
        finishModelRequest(record);
      }
      send(response, {
        schema_version: schema,
        command,
        binding,
        model_grant_state: state,
        oauth_grant_state: state,
        model_new_requests_rejected: true,
        oauth_new_requests_rejected: true,
        surfaces_transitioned_atomically: true,
        model_active_request_count_at_revoke: modelActiveRequestCountAtRevoke,
        oauth_active_request_count_at_revoke: oauthActiveRequestCountAtRevoke,
        model_cancellation_initiated_request_count:
          currentSegment.modelCancellationInitiatedRequestCount,
        oauth_cancellation_initiated_request_count:
          currentSegment.oauthCancellationInitiatedRequestCount,
      });
      return;
    }
    if (state !== 'revoking') { reject(response); return; }
    if (command === 'cancel_inflight') {
      currentSegment.modelCancelledInflightRequestCount =
        currentSegment.modelCancellationInitiatedRequestCount;
      currentSegment.oauthCancelledInflightRequestCount =
        currentSegment.oauthCancellationInitiatedRequestCount;
      send(response, {
        schema_version: schema,
        command,
        binding,
        model_cancelled_inflight_request_count:
          currentSegment.modelCancelledInflightRequestCount,
        oauth_cancelled_inflight_request_count:
          currentSegment.oauthCancelledInflightRequestCount,
        bulk_cancellation_complete:
          currentSegment.activeModelRequestCount === 0 &&
          currentSegment.activeOauthRequestCount === 0,
      });
      return;
    }
    if (command === 'drain_streams') {
      send(response, {
        schema_version: schema,
        command,
        binding,
        model_gateway_streams_drained: currentSegment.activeModelRequestCount === 0,
        oauth_gateway_streams_drained: currentSegment.activeOauthRequestCount === 0,
      });
      return;
    }
    if (command === 'observe_quiescence') {
      send(response, {
        schema_version: schema,
        command,
        binding,
        model_active_request_count: currentSegment.activeModelRequestCount,
        oauth_active_request_count: currentSegment.activeOauthRequestCount,
      });
      return;
    }
    if (command === 'seal_usage') {
      if (JSON.stringify(payload.model_runtime) !== JSON.stringify(modelRuntime) ||
          payload.attempt_gateway_policy_sha256 !== attemptPolicySha256 ||
          attemptPolicy === null) {
        reject(response); return;
      }
      if (
        currentSegment.activeModelRequestCount !== 0 ||
        currentSegment.activeOauthRequestCount !== 0
      ) { reject(response); return; }
      state = 'revoked';
      send(response, {
        schema_version: schema,
        command,
        binding,
        model_runtime: modelRuntime,
        model_runtime_observation: {
          schema_version: 'agent-memory-lab.gateway-model-runtime-observation/v3',
          provider: 'codex',
          model_runtime: modelRuntime,
          inference_request_count: currentSegment.modelProviderRequestCount,
          request_envelope_observed_count: currentSegment.modelProviderRequestCount,
          response_model_observed_count: 0,
          claude_stream_error_response_count: 0,
          resolution_source: currentSegment.modelProviderRequestCount === 0
            ? 'not_observed'
            : 'request_model_identity',
          requested_model_observed_at_gateway:
            currentSegment.modelProviderRequestCount !== 0,
          resolved_model_observed_at_gateway:
            currentSegment.modelProviderRequestCount !== 0,
          inference_parameter_capture_complete:
            currentSegment.modelProviderRequestCount !== 0,
          raw_request_bodies_persisted: false,
          local_catalog_fallback_request_count: 0,
          local_catalog_fallback_request_counts_before_inference_request:
            Array(currentSegment.modelProviderRequestCount).fill(0),
        },
        attempt_gateway_policy_evidence: {
          schema_version: 'agent-memory-lab.attempt-gateway-evidence/v1',
          policy_sha256: attemptPolicySha256,
          model: surfacePolicyEvidence(
            'model',
            attemptPolicy.model,
            currentSegment.modelProviderRequestCount,
            currentSegment.modelDeniedRequestCount
          ),
          oauth: surfacePolicyEvidence(
            'oauth',
            attemptPolicy.oauth,
            currentSegment.oauthProviderRequestCount,
            currentSegment.oauthDeniedRequestCount
          ),
        },
        model_usage: currentSegment.modelUsage,
        model_provider_request_count: currentSegment.modelProviderRequestCount,
        oauth_provider_request_count: currentSegment.oauthProviderRequestCount,
        model_denied_request_count: currentSegment.modelDeniedRequestCount,
        oauth_denied_request_count: currentSegment.oauthDeniedRequestCount,
        model_cancelled_inflight_request_count:
          currentSegment.modelCancelledInflightRequestCount,
        oauth_cancelled_inflight_request_count:
          currentSegment.oauthCancelledInflightRequestCount,
        late_model_usage_event_count: currentSegment.lateModelUsageEventCount,
        unknown_late_usage_event_count: currentSegment.unknownLateUsageEventCount,
        model_active_request_count_at_seal: currentSegment.activeModelRequestCount,
        oauth_active_request_count_at_seal: currentSegment.activeOauthRequestCount,
        model_streams_drained: true,
        oauth_streams_drained: true,
        model_usage_segment_sealed: true,
        oauth_usage_segment_sealed: true,
        model_grant_state: state,
        oauth_grant_state: state,
        model_grant_state_transitions: ['active', 'revoking', 'revoked'],
        oauth_grant_state_transitions: ['active', 'revoking', 'revoked'],
        model_usage_event_count: currentSegment.modelUsageEventCount,
        raw_request_or_response_bodies_persisted: false,
        raw_authorization_material_persisted: false,
      });
      return;
    }
    reject(response, 400);
  });
});

model.listen(8080, '0.0.0.0');
oauth.listen(8082, '0.0.0.0');
control.listen(8090, '127.0.0.1');
"""

_MODEL_PROBE = r"""
const http = require('http');
const request = http.request({
  hostname: process.argv[1], port: 8080, method: 'POST',
  path: '/backend-api/codex/responses', headers: {'connection': 'close'},
}, response => {
  response.resume();
  response.on('end', () => process.stdout.write(JSON.stringify({
    status: response.statusCode,
    fixture: response.headers['x-agent-memory-lab-fixture'] || null,
    gateway_state: response.headers['x-agent-memory-lab-gateway-state'] || null,
  })));
});
request.setTimeout(3000, () => request.destroy());
request.on('error', () => process.exit(3));
request.end('{}');
"""

_DELAYED_MODEL_PROBE = r"""
const http = require('http');
let finished = false;
function finish(event) {
  if (finished) return;
  finished = true;
  process.stdout.write(JSON.stringify({event}) + '\n');
}
const request = http.request({
  hostname: process.argv[1], port: 8080, method: 'POST',
  path: '/fixture/delayed-stream', headers: {'connection': 'close'},
}, response => {
  if (
    response.statusCode !== 200 ||
    response.headers['x-agent-memory-lab-fixture'] !== 'delayed-stream'
  ) {
    response.resume();
    process.stderr.write(`unexpected delayed-stream response: ${response.statusCode}\n`);
    process.exitCode = 4;
    return;
  }
  process.stdout.write('started\n');
  response.on('aborted', () => finish('aborted'));
  response.on('end', () => finish('ended'));
  response.on('close', () => finish('closed'));
  response.resume();
});
request.setTimeout(10000, () => request.destroy());
request.on('error', error => {
  process.stderr.write(error.message + '\n');
  process.exit(3);
});
request.end('{}');
"""

_OAUTH_PROBE = r"""
const net = require('net');
const socket = net.connect(8082, process.argv[1]);
let value = '';
socket.setTimeout(3000, () => socket.destroy());
socket.on('connect', () => socket.write(
  'CONNECT auth.openai.com:443 HTTP/1.1\r\nHost: auth.openai.com:443\r\n\r\n'
));
socket.on('data', chunk => value += chunk.toString('utf8'));
socket.on('end', () => process.stdout.write(JSON.stringify({first_line: value.split('\r\n')[0]})));
socket.on('error', () => process.exit(3));
"""

_CONNECTIVITY_PROBE = r"""
const net = require('net');
const socket = net.connect(Number(process.argv[2]), process.argv[1]);
let done = false;
function finish(connected) {
  if (done) return;
  done = true;
  process.stdout.write(JSON.stringify({connected}));
  socket.destroy();
}
socket.setTimeout(1200, () => finish(false));
socket.on('connect', () => finish(true));
socket.on('error', () => finish(false));
"""


def _run(
    arguments: tuple[str, ...],
    timeout: float | None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _fixture_available() -> bool:
    try:
        daemon = _run(("docker", "version", "--format", "{{.Server.Version}}"), 5.0)
        image = _run(("docker", "image", "inspect", PINNED_NODE_IMAGE), 5.0)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return daemon.returncode == 0 and image.returncode == 0


@pytest.mark.skipif(
    not _fixture_available(),
    reason="requires Docker and the exact local pinned provider image",
)
def test_real_docker_runtime_proves_credential_free_topology_revoke_and_cleanup() -> None:
    suffix = uuid.uuid4().hex[:10]
    identity = CodingTaskGatewayIdentity(
        identity_id=f"gateway-{suffix}",
        coding_task_id=f"task-{suffix}",
        provider=AgentProvider.CODEX,
    )
    bundle = build_declared_gateway_bundle(
        identity=identity,
        image_ref=PINNED_NODE_IMAGE,
        agent_network_name=f"aml-agent-{suffix}",
        egress_network_name=f"aml-egress-{suffix}",
        deployment_container_name=f"aml-gateway-{suffix}",
        model_network_alias=f"model-{suffix}",
        oauth_network_alias=f"oauth-{suffix}",
    )
    program = GatewaySidecarProgram(
        node_executable=PurePosixPath("/usr/local/bin/node"),
        server_source=_FIXTURE_SERVER,
        server_source_sha256=hashlib.sha256(_FIXTURE_SERVER.encode()).hexdigest(),
    )
    attempt_policy = build_subscription_attempt_gateway_policy(
        policy_id=f"attempt-{suffix}",
        gateway_bundle=bundle,
        model_max_provider_requests_per_attempt=100,
        model_max_concurrent_provider_requests=4,
        model_max_provider_requests_per_window=20,
        model_rate_window_seconds=60,
        oauth_max_provider_requests_per_attempt=20,
        oauth_max_concurrent_provider_requests=2,
        oauth_max_provider_requests_per_window=10,
        oauth_rate_window_seconds=60,
    )
    runtime: ProductionDeclaredGatewayRuntime | None = None
    agent_id: str | None = None
    delayed_probe: subprocess.Popen[str] | None = None
    try:
        runtime = ProductionDeclaredGatewayRuntime.open_deployment(
            gateway_bundle=bundle,
            sidecar_program=program,
            oauth_bootstrap_policy=OAuthBootstrapGatewayPolicy(
                policy_id=f"oauth-bootstrap-{suffix}",
                allowed_oauth_routes=bundle.oauth.allowed_routes,
                max_provider_requests=20,
                max_concurrent_provider_requests=2,
                rate=FixedWindowRatePolicy(
                    max_provider_requests=10,
                    window_seconds=60,
                    window_origin=RateWindowOrigin.BOOTSTRAP_ACTIVATION,
                ),
                work_timeout_seconds=300,
                close_timeout_seconds=30,
            ),
            cleanup_identity_id=f"cleanup-{suffix}",
            production_run_id=f"run-{suffix}",
            command_runner=_run,
            monotonic_clock=__import__("time").monotonic,
            operation_timeout_seconds=10.0,
        )
        runtime.open_oauth_bootstrap(bootstrap_id=f"bootstrap-{suffix}")
        bootstrap_close = runtime.close_oauth_bootstrap()
        assert bootstrap_close.oauth_provider_request_count == 0
        assert bootstrap_close.model_provider_request_count == 0
        created = _run(
            (
                "docker",
                "create",
                "--name",
                f"aml-probe-{suffix}",
                "--pull",
                "never",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--network",
                runtime.agent_network_name,
                PINNED_NODE_IMAGE,
                "node",
                "-e",
                "setInterval(() => {}, 10000)",
            ),
            10.0,
        )
        assert created.returncode == 0
        agent_id = created.stdout.strip()
        assert _run(("docker", "start", agent_id), 10.0).returncode == 0

        runtime.activate_attempt(
            attempt_id="attempt-1",
            grant_id="grant-1",
            model_runtime=ModelRuntimeDeclaration(
                requested_model_id="credential-free-fixture",
                resolved_model_id="credential-free-fixture",
                model_request_parameters=(ModelRequestParameter("temperature", 0.0),),
            ),
            attempt_gateway_policy=attempt_policy,
            agent_phase_timeout_seconds=30,
            control_timeout_seconds=5.0,
        )

        model_before = _exec_json(
            agent_id,
            _MODEL_PROBE,
            bundle.model.endpoint.network_alias,
        )
        oauth_before = _exec_json(
            agent_id,
            _OAUTH_PROBE,
            bundle.oauth.endpoint.network_alias,
        )
        control_from_agent = _exec_json(
            agent_id,
            _CONNECTIVITY_PROBE,
            bundle.model.endpoint.network_alias,
            "8090",
        )
        general_network = _exec_json(
            agent_id,
            _CONNECTIVITY_PROBE,
            "1.1.1.1",
            "443",
        )
        assert model_before == {
            "status": 503,
            "fixture": "credential-free-no-provider",
            "gateway_state": None,
        }
        assert oauth_before == {"first_line": "HTTP/1.1 503 Service Unavailable"}
        assert control_from_agent == {"connected": False}
        assert general_network == {"connected": False}
        delayed_probe = _start_delayed_model_probe(
            agent_id,
            bundle.model.endpoint.network_alias,
        )

        def stop_after_revoke(_remaining: float) -> int:
            denied = _exec_json(
                agent_id,
                _MODEL_PROBE,
                bundle.model.endpoint.network_alias,
            )
            assert denied == {
                "status": 403,
                "fixture": None,
                "gateway_state": "denied",
            }
            assert delayed_probe is not None
            assert _finish_delayed_model_probe(delayed_probe)["event"] in {
                "aborted",
                "closed",
            }
            assert _run(("docker", "stop", "-t", "1", agent_id), 5.0).returncode == 0
            return 1

        closed = runtime.close_attempt(
            grant_id="grant-1",
            close_timeout_seconds=10,
            stop_agent_processes=stop_after_revoke,
            drain_agent_process_streams=lambda _remaining: True,
            observe_agent_process_count=lambda _remaining: 0,
            before_usage_seal=lambda _remaining: True,
        )
        assert (
            closed.grant_evidence.gateway_revocation_started.model_active_request_count_at_revoke
            == 1
        )
        assert (
            closed.grant_evidence.gateway_revocation_started.model_cancellation_initiated_request_count
            == 1
        )
        assert closed.grant_evidence.model_usage == ModelUsageDelta(7, 3)
        assert closed.grant_evidence.model_request_count == 1
        assert closed.grant_evidence.oauth_request_count == 0
        assert closed.grant_evidence.model_cancelled_inflight_request_count == 1
        assert closed.grant_evidence.late_model_usage_event_count == 1
        assert closed.grant_evidence.model_usage_event_count == 1
        assert closed.grant_evidence.unknown_late_usage_event_count == 0

        assert _run(("docker", "start", agent_id), 5.0).returncode == 0
        runtime.activate_attempt(
            attempt_id="attempt-2",
            grant_id="grant-2",
            model_runtime=ModelRuntimeDeclaration(
                requested_model_id="credential-free-fixture",
                resolved_model_id="credential-free-fixture",
                model_request_parameters=(ModelRequestParameter("temperature", 0.0),),
            ),
            attempt_gateway_policy=attempt_policy,
            agent_phase_timeout_seconds=30,
            control_timeout_seconds=5.0,
        )

        def stop_second_attempt(_remaining: float) -> int:
            assert _run(("docker", "stop", "-t", "1", agent_id), 5.0).returncode == 0
            return 1

        second_closed = runtime.close_attempt(
            grant_id="grant-2",
            close_timeout_seconds=10,
            stop_agent_processes=stop_second_attempt,
            drain_agent_process_streams=lambda _remaining: True,
            observe_agent_process_count=lambda _remaining: 0,
            before_usage_seal=lambda _remaining: True,
        )
        assert second_closed.grant_evidence.attempt_id == "attempt-2"
        assert second_closed.grant_evidence.grant_id == "grant-2"
        assert second_closed.grant_evidence.model_usage == ModelUsageDelta.zero()
        assert second_closed.grant_evidence.model_request_count == 0
        assert second_closed.grant_evidence.oauth_request_count == 0
        assert second_closed.grant_evidence.model_cancelled_inflight_request_count == 0
        assert second_closed.grant_evidence.late_model_usage_event_count == 0
        assert second_closed.grant_evidence.model_usage_event_count == 0
        assert second_closed.grant_evidence.unknown_late_usage_event_count == 0
        assert runtime.enter_finalization(control_timeout_seconds=5.0).model_usage == (
            ModelUsageDelta.zero()
        )

        assert _run(("docker", "rm", "-f", agent_id), 5.0).returncode == 0
        agent_id = None
        runtime.close_deployment(operation_timeout_seconds=10.0)
        assert runtime.deployment_closed is True
    finally:
        if delayed_probe is not None and delayed_probe.poll() is None:
            delayed_probe.kill()
            delayed_probe.communicate(timeout=5.0)
        if agent_id is not None:
            _run(("docker", "rm", "-f", agent_id), 5.0)
        if runtime is not None and not runtime.deployment_closed:
            with suppress(Exception):
                runtime.close_deployment(operation_timeout_seconds=10.0)


def _exec_json(container_id: str, source: str, *arguments: str) -> dict[str, object]:
    completed = _run(
        ("docker", "exec", container_id, "node", "-e", source, *arguments),
        5.0,
    )
    assert completed.returncode == 0, completed.stderr
    value = json.loads(completed.stdout)
    assert type(value) is dict
    return value


def _start_delayed_model_probe(
    container_id: str,
    model_network_alias: str,
) -> subprocess.Popen[str]:
    process = subprocess.Popen(
        (
            "docker",
            "exec",
            container_id,
            "node",
            "-e",
            _DELAYED_MODEL_PROBE,
            model_network_alias,
        ),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        ready = selector.select(timeout=5.0)
    if not ready:
        process.kill()
        stdout, stderr = process.communicate(timeout=5.0)
        pytest.fail(f"delayed model stream did not start: stdout={stdout!r}, stderr={stderr!r}")
    started = process.stdout.readline()
    if started != "started\n":
        stdout, stderr = process.communicate(timeout=5.0)
        pytest.fail(
            "delayed model stream returned no start acknowledgement: "
            f"stdout={(started + stdout)!r}, stderr={stderr!r}"
        )
    return process


def _finish_delayed_model_probe(process: subprocess.Popen[str]) -> dict[str, object]:
    stdout, stderr = process.communicate(timeout=5.0)
    assert process.returncode == 0, stderr
    value = json.loads(stdout)
    assert type(value) is dict
    return value
