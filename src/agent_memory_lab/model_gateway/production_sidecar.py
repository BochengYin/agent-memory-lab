"""Exact production Node program for the provider-forwarding declared gateway.

The sidecar is deliberately shipped as one digest-bound source string.  The Docker
runtime injects only the already-validated topology declaration; request bodies,
headers, authorization material, and provider response bodies remain transient
stream data and never enter the sidecar ledger or control responses.
"""

from __future__ import annotations

import hashlib
from pathlib import PurePosixPath

from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram

PRODUCTION_GATEWAY_SIDECAR_SOURCE = r"""
'use strict';

const crypto = require('crypto');
const http = require('http');
const https = require('https');
const net = require('net');
const {TextDecoder} = require('util');
const {performance} = require('perf_hooks');

const SCHEMA = 'agent-memory-lab.declared-gateway-control/v2';
const POLICY_SCHEMA = 'agent-memory-lab.attempt-gateway-policy/v1';
const EVIDENCE_SCHEMA = 'agent-memory-lab.attempt-gateway-evidence/v1';
const MODEL_OBSERVATION_SCHEMA =
  'agent-memory-lab.gateway-model-runtime-observation/v3';
const BOOTSTRAP_POLICY_SCHEMA = 'agent-memory-lab.oauth-bootstrap-policy/v1';
const MAX_CONTROL_BYTES = 64 * 1024;
const MAX_USAGE_LINE_BYTES = 4 * 1024 * 1024;
const MAX_MODEL_REQUEST_OBSERVATION_BYTES = 1024 * 1024;
const MAX_MODEL_RESPONSE_EVENT_BYTES = 4 * 1024 * 1024;
// Keep each control response small while retaining the complete progress history
// permitted by the production policy: 100 requests, concurrency 4, and a 7200s
// Agent phase produce at most 4 * 100 + 4 * (7200 / 10) = 3280 events.
const MAX_PROGRESS_EVENTS_PER_PAGE = 256;
const MAX_PROGRESS_BUFFER_EVENTS = 4096;
const MAX_STREAMED_REQUEST_BYTES = 32 * 1024 * 1024;
const MAX_JSON_NESTING_DEPTH = 256;
const MAX_SELECTED_JSON_STRING_BYTES = 4096;
const MAX_JSON_NUMBER_BYTES = 128;
const CODEX_LOCAL_CATALOG_TARGET =
  '/backend-api/codex/models?client_version=0.144.1';
const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}$/;
const SHA256 = /^[0-9a-f]{64}$/;
const AUTHORITY = new RegExp(
  '^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)+' +
  '[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?:443$'
);
const utf8 = new TextDecoder('utf-8', {fatal: true});

function failStartup() {
  process.exit(90);
}

function asciiJsonString(value) {
  return JSON.stringify(value).replace(/[\u0080-\uffff]/g, character =>
    `\\u${character.charCodeAt(0).toString(16).padStart(4, '0')}`
  );
}

function canonicalJson(value) {
  if (value === null) return 'null';
  if (typeof value === 'string') return asciiJsonString(value);
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'number') {
    if (!Number.isSafeInteger(value)) throw new Error('non-canonical number');
    return String(value);
  }
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`;
  if (typeof value === 'object') {
    return `{${Object.keys(value).sort().map(key =>
      `${asciiJsonString(key)}:${canonicalJson(value[key])}`
    ).join(',')}}`;
  }
  throw new Error('unsupported JSON value');
}

function parseCanonicalJson(raw) {
  if (typeof raw !== 'string' || Buffer.byteLength(raw, 'utf8') > MAX_CONTROL_BYTES) {
    throw new Error('bounded canonical JSON required');
  }
  const payload = JSON.parse(raw);
  if (raw !== canonicalJson(payload)) throw new Error('non-canonical JSON');
  return payload;
}

function exactKeys(value, keys) {
  return value !== null && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).sort().join('\0') === [...keys].sort().join('\0');
}

function exactArray(value, predicate, maximum = 1024) {
  return Array.isArray(value) && value.length <= maximum && value.every(predicate);
}

function safePositiveInteger(value, maximum) {
  return Number.isSafeInteger(value) && value >= 1 && value <= maximum;
}

function safeNonNegativeInteger(value, maximum = 10000000) {
  return Number.isSafeInteger(value) && value >= 0 && value <= maximum;
}

function sha256Hex(value) {
  return crypto.createHash('sha256').update(value, 'utf8').digest('hex');
}

function parseEnvironmentJson(name) {
  const raw = process.env[name];
  if (typeof raw !== 'string') failStartup();
  try {
    return parseCanonicalJson(raw);
  } catch (_error) {
    failStartup();
  }
}

function validateEnvironmentRoutes(value, allowedMethods) {
  if (!exactArray(value, route =>
    exactKeys(route, ['method', 'target']) &&
    allowedMethods.includes(route.method) &&
    typeof route.target === 'string' && route.target.length > 0 &&
    !route.target.includes('\0')
  )) failStartup();
  const keys = value.map(route => `${route.method}\0${route.target}`);
  if (keys.join('\0') !== [...new Set(keys)].sort().join('\0')) failStartup();
  return Object.freeze(value.map(route => Object.freeze({...route})));
}

function validateAuthorities(value) {
  if (!exactArray(value, item => typeof item === 'string' && AUTHORITY.test(item), 8)) {
    failStartup();
  }
  if (value.length !== 1 || value.join('\0') !== [...new Set(value)].sort().join('\0')) {
    failStartup();
  }
  return Object.freeze([...value]);
}

const taskId = process.env.AML_CODING_TASK_ID;
const gatewayIdentityId = process.env.AML_GATEWAY_IDENTITY_ID;
const modelPort = Number(process.env.AML_MODEL_PORT);
const oauthPort = Number(process.env.AML_OAUTH_PORT);
const controlPort = Number(process.env.AML_CONTROL_PORT);
const controlBindHost = process.env.AML_CONTROL_BIND_HOST;
const sourceSha256 = process.env.AML_SIDECAR_SOURCE_SHA256;
if (
  typeof taskId !== 'string' || !SAFE_ID.test(taskId) ||
  typeof gatewayIdentityId !== 'string' || !SAFE_ID.test(gatewayIdentityId) ||
  modelPort !== 8080 || oauthPort !== 8082 || controlPort !== 8090 ||
  controlBindHost !== '127.0.0.1' ||
  process.env.AML_RAW_PERSISTENCE_DISABLED !== '1' ||
  typeof sourceSha256 !== 'string' || !SHA256.test(sourceSha256)
) failStartup();

const modelRoutes = validateEnvironmentRoutes(
  parseEnvironmentJson('AML_MODEL_ROUTES'), ['GET', 'POST']
);
const oauthRoutes = validateEnvironmentRoutes(
  parseEnvironmentJson('AML_OAUTH_ROUTES'), ['CONNECT']
);
const modelUpstreamAuthorities = validateAuthorities(
  parseEnvironmentJson('AML_MODEL_UPSTREAM_AUTHORITIES')
);
const oauthUpstreamAuthorities = validateAuthorities(
  parseEnvironmentJson('AML_OAUTH_UPSTREAM_AUTHORITIES')
);
if (!oauthRoutes.every(route => oauthUpstreamAuthorities.includes(route.target))) failStartup();
const hasClaudeInferenceRoute = modelRoutes.some(
  route => route.method === 'POST' && route.target.startsWith('/v1/messages')
);
const hasCodexInferenceRoute = modelRoutes.some(
  route => route.method === 'POST' && route.target === '/backend-api/codex/responses'
);
if (hasClaudeInferenceRoute === hasCodexInferenceRoute) failStartup();
const modelObservationProvider = hasClaudeInferenceRoute ? 'claude_code' : 'codex';

let bootstrapState = 'none';
let bootstrapCompleted = false;
let bootstrapBinding = null;
let bootstrapPolicy = null;
let bootstrapSegment = null;
let attemptState = 'none';
let attemptBinding = null;
let modelRuntime = null;
let attemptPolicy = null;
let currentAttemptSegment = null;
let finalizationEntered = false;
let nextRequestId = 1;
let unknownLateUsageEventCount = 0;
let usageAttributionPoisoned = false;
const activeRequests = new Map();

function routeKey(method, target) {
  return `${method}\0${target}`;
}

function policyRoute(surface, route) {
  return {surface, method: route.method, target: route.target};
}

function validateBinding(value, bootstrap = false) {
  const keys = bootstrap
    ? ['coding_task_id', 'gateway_identity_id', 'bootstrap_id']
    : ['coding_task_id', 'gateway_identity_id', 'attempt_id', 'grant_id'];
  if (!exactKeys(value, keys) || value.coding_task_id !== taskId ||
      value.gateway_identity_id !== gatewayIdentityId ||
      !keys.slice(2).every(key => typeof value[key] === 'string' && SAFE_ID.test(value[key]))) {
    return false;
  }
  return true;
}

function sameValue(left, right) {
  try { return canonicalJson(left) === canonicalJson(right); }
  catch (_error) { return false; }
}

const MODEL_RUNTIME_PARAMETER_SPECS = {
  claude_code: [
    {name: 'max_output_tokens', path: ['max_output_tokens'], declarable: false},
    {name: 'max_tokens', path: ['max_tokens'], declarable: true},
    {name: 'parallel_tool_calls', path: ['parallel_tool_calls'], declarable: false},
    {name: 'reasoning_effort', path: ['reasoning_effort'], declarable: false},
    {name: 'reasoning_summary', path: ['reasoning_summary'], declarable: false},
    {name: 'seed', path: ['seed'], declarable: false},
    {name: 'service_tier', path: ['service_tier'], declarable: true},
    {name: 'temperature', path: ['temperature'], declarable: true},
    {
      name: 'thinking_budget_tokens',
      path: ['thinking', 'budget_tokens'],
      declarable: true,
    },
    {name: 'top_k', path: ['top_k'], declarable: true},
    {name: 'top_p', path: ['top_p'], declarable: true},
    {name: 'verbosity', path: ['verbosity'], declarable: false},
  ],
  codex: [
    {name: 'max_output_tokens', path: ['max_output_tokens'], declarable: true},
    {name: 'max_tokens', path: ['max_tokens'], declarable: false},
    {name: 'parallel_tool_calls', path: ['parallel_tool_calls'], declarable: true},
    {name: 'reasoning_effort', path: ['reasoning', 'effort'], declarable: true},
    {name: 'reasoning_summary', path: ['reasoning', 'summary'], declarable: true},
    {name: 'seed', path: ['seed'], declarable: true},
    {name: 'service_tier', path: ['service_tier'], declarable: true},
    {name: 'temperature', path: ['temperature'], declarable: true},
    {
      name: 'thinking_budget_tokens',
      path: ['thinking', 'budget_tokens'],
      declarable: false,
    },
    {name: 'top_k', path: ['top_k'], declarable: false},
    {name: 'top_p', path: ['top_p'], declarable: true},
    {name: 'verbosity', path: ['text', 'verbosity'], declarable: true},
  ],
};

function validateModelRuntime(value) {
  if (!exactKeys(value, [
    'requested_model_id', 'resolved_model_id', 'model_request_parameters',
  ]) || typeof value.requested_model_id !== 'string' ||
      typeof value.resolved_model_id !== 'string' ||
      value.requested_model_id.length === 0 || value.resolved_model_id.length === 0 ||
      !exactArray(value.model_request_parameters, parameter => {
        if (!exactKeys(parameter, ['name', 'value', 'value_type']) ||
            typeof parameter.name !== 'string' || parameter.name.length === 0) return false;
        if (parameter.value_type === 'string') return typeof parameter.value === 'string';
        if (parameter.value_type === 'boolean') return typeof parameter.value === 'boolean';
        if (parameter.value_type === 'integer' || parameter.value_type === 'float') {
          return typeof parameter.value === 'string' && parameter.value.length > 0;
        }
        return false;
      }, 256)) return false;
  const names = value.model_request_parameters.map(parameter => parameter.name);
  if (
    names.length !== new Set(names).size ||
    names.join('\0') !== [...names].sort().join('\0')
  ) return false;
  const specs = MODEL_RUNTIME_PARAMETER_SPECS[modelObservationProvider];
  if (!Array.isArray(specs)) return false;
  const declarableNames = new Set(
    specs.filter(spec => spec.declarable).map(spec => spec.name)
  );
  return (
    modelObservationProvider === 'claude_code' ||
    value.requested_model_id === value.resolved_model_id
  ) && names.every(name => declarableNames.has(name));
}

function validateRate(value, maximum, expectedOrigin) {
  return exactKeys(value, ['max_provider_requests', 'window_origin', 'window_seconds']) &&
    safePositiveInteger(value.max_provider_requests, maximum) &&
    safePositiveInteger(value.window_seconds, 86400) &&
    value.window_origin === expectedOrigin;
}

function validatePolicyRoutes(value, surface, declared) {
  return exactArray(value, route =>
    exactKeys(route, ['method', 'surface', 'target']) &&
    route.surface === surface && typeof route.method === 'string' &&
    typeof route.target === 'string'
  ) && sameValue(value, declared.map(route => policyRoute(surface, route)));
}

function validateSurfacePolicy(value, surface, declared) {
  return exactKeys(value, [
    'allowed_routes', 'max_concurrent_provider_requests',
    'max_provider_requests_per_attempt', 'rate', 'surface',
  ]) && value.surface === surface &&
    validatePolicyRoutes(value.allowed_routes, surface, declared) &&
    safePositiveInteger(value.max_provider_requests_per_attempt, 1000000) &&
    safePositiveInteger(
      value.max_concurrent_provider_requests,
      value.max_provider_requests_per_attempt
    ) && validateRate(
      value.rate, value.max_provider_requests_per_attempt, 'attempt_activation'
    );
}

function validateAttemptPolicy(value) {
  return exactKeys(value, ['budget', 'model', 'oauth', 'policy_id', 'schema_version']) &&
    value.schema_version === POLICY_SCHEMA &&
    typeof value.policy_id === 'string' && SAFE_ID.test(value.policy_id) &&
    exactKeys(value.budget, [
      'authorization', 'monetary_limit_microusd', 'token_limit',
    ]) && value.budget.authorization === 'oauth_subscription_unlimited' &&
    value.budget.monetary_limit_microusd === null && value.budget.token_limit === null &&
    validateSurfacePolicy(value.model, 'model', modelRoutes) &&
    validateSurfacePolicy(value.oauth, 'oauth', oauthRoutes);
}

function progressHistoryCapacityIsSufficient(policy, phaseTimeoutSeconds) {
  // Per request: admitted, response-started, first response-activity, terminal.
  // Further activity is emitted no more than once per ten seconds per active slot.
  const requestBound = 4 * policy.model.max_provider_requests_per_attempt;
  const intervalBound = policy.model.max_concurrent_provider_requests *
    Math.floor(phaseTimeoutSeconds / 10);
  const eventBound = requestBound + intervalBound;
  return Number.isSafeInteger(eventBound) &&
    eventBound <= MAX_PROGRESS_BUFFER_EVENTS;
}

function validateBootstrapPolicy(value) {
  return exactKeys(value, [
    'allowed_oauth_routes', 'close_timeout_seconds', 'max_concurrent_provider_requests',
    'max_provider_requests', 'model_surface_available', 'policy_id', 'rate',
    'schema_version', 'work_timeout_seconds',
  ]) && value.schema_version === BOOTSTRAP_POLICY_SCHEMA &&
    typeof value.policy_id === 'string' && SAFE_ID.test(value.policy_id) &&
    validatePolicyRoutes(value.allowed_oauth_routes, 'oauth', oauthRoutes) &&
    safePositiveInteger(value.max_provider_requests, 10000) &&
    safePositiveInteger(value.max_concurrent_provider_requests, value.max_provider_requests) &&
    validateRate(value.rate, value.max_provider_requests, 'bootstrap_activation') &&
    safePositiveInteger(value.work_timeout_seconds, 86400) &&
    safePositiveInteger(value.close_timeout_seconds, 86400) &&
    value.model_surface_available === false;
}

function emptyUsage() {
  return {
    input_tokens: 0,
    output_tokens: 0,
    cache_read_input_tokens: 0,
    cache_creation_input_tokens: 0,
  };
}

function openSurfaceLedger(surface, routes, policy, activatedAt) {
  const routeStatistics = new Map();
  for (const route of routes) {
    routeStatistics.set(routeKey(route.method, route.target), {
      route: policyRoute(surface, route),
      received_request_count: 0,
      provider_request_count: 0,
      denied_request_count: 0,
    });
  }
  return {
    surface,
    policy,
    activatedAt,
    routeStatistics,
    denials: new Map(),
    statuses: new Map(),
    requestsWithoutStatusCount: 0,
    receivedRequestCount: 0,
    providerRequestCount: 0,
    deniedRequestCount: 0,
    activeRequestCount: 0,
    maximumConcurrent: 0,
    rateWindowIndex: 0,
    rateWindowCount: 0,
    maximumRateWindowCount: 0,
    provider429Count: 0,
    latencyCount: 0,
    latencyMinimum: null,
    latencyMaximum: 0,
    latencyTotal: 0,
    requestLimitDeniedCount: 0,
    concurrencyLimitDeniedCount: 0,
    rateLimitDeniedCount: 0,
    pendingRequestCount: 0,
  };
}

function openAttemptSegment(binding, runtime, policy) {
  const activatedAt = performance.now();
  return {
    binding,
    modelRuntime: runtime,
    policy,
    model: openSurfaceLedger('model', modelRoutes, policy.model, activatedAt),
    oauth: openSurfaceLedger('oauth', oauthRoutes, policy.oauth, activatedAt),
    modelUsage: emptyUsage(),
    modelUsageEventCount: 0,
    progressEvents: [],
    nextProgressSequenceNumber: 1,
    progressHistoryComplete: true,
    progressAcknowledgedSequenceNumber: 0,
    progressMaximumDeliveredSequenceNumber: 0,
    lateModelUsageEventCount: 0,
    requestEnvelopeObservedCount: 0,
    requestedModelObservedCount: 0,
    responseModelObservedCount: 0,
    claudeStreamErrorResponseCount: 0,
    inferenceParameterCompleteCount: 0,
    localCatalogFallbackRequestCount: 0,
    nextModelInferenceRequestArrivalSequence: 0,
    admittedModelInferenceRequestArrivals: [],
    modelObservationPoisoned: false,
    modelObservationFailureReason: null,
    modelCancellationInitiatedRequestCount: 0,
    oauthCancellationInitiatedRequestCount: 0,
    modelCancelledInflightRequestCount: 0,
    oauthCancelledInflightRequestCount: 0,
    cancellationComplete: false,
    drainObserved: false,
    quiescenceObserved: false,
    sealed: false,
  };
}

function recordModelProgress(segment, kind, requestSequenceNumber) {
  if (segment === null || segment.sealed) return;
  if (segment.progressEvents.length >= MAX_PROGRESS_BUFFER_EVENTS) {
    segment.progressHistoryComplete = false;
    return;
  }
  segment.progressEvents.push({
    sequence_number: segment.nextProgressSequenceNumber++,
    request_sequence_number: requestSequenceNumber + 1,
    kind,
  });
}

function providerTransportFailureKind(error) {
  const code = (
    error !== null && typeof error === 'object' && typeof error.code === 'string'
  ) ? error.code : '';
  if (code === 'ECONNRESET') return 'connection_reset';
  if (['ETIMEDOUT', 'ESOCKETTIMEDOUT', 'ERR_HTTP_REQUEST_TIMEOUT'].includes(code)) {
    return 'connection_timeout';
  }
  if (code === 'ECONNREFUSED') return 'connection_refused';
  if (['ENETUNREACH', 'EHOSTUNREACH'].includes(code)) return 'network_unreachable';
  if (['ENOTFOUND', 'EAI_AGAIN'].includes(code)) return 'dns_failed';
  if (
    code.startsWith('ERR_TLS_') || code.startsWith('CERT_') ||
    ['DEPTH_ZERO_SELF_SIGNED_CERT', 'UNABLE_TO_VERIFY_LEAF_SIGNATURE'].includes(code)
  ) return 'tls_failed';
  if (code === 'ERR_STREAM_PREMATURE_CLOSE') return 'stream_premature_close';
  if (['ABORT_ERR', 'ECONNABORTED', 'ERR_REQUEST_ABORTED'].includes(code)) {
    return 'request_aborted';
  }
  return 'unclassified';
}

function observeProviderTransportFailure(record, error) {
  if (record.providerTransportFailureObserved) return;
  record.providerTransportFailureObserved = true;
  recordModelProgress(
    record.segment,
    `model_response_transport_error_${providerTransportFailureKind(error)}`,
    record.arrivalSequence
  );
}

function observeContractIncompleteSubtype(record) {
  if (
    !record.responseModelRequired || record.responseModelObserved ||
    record.claudeStreamErrorObserved || record.contractIncompleteSubtypeObserved
  ) return;
  record.contractIncompleteSubtypeObserved = true;
  recordModelProgress(
    record.segment,
    record.responsePayloadObserved
      ? 'model_response_contract_incomplete_unrecognized'
      : 'model_response_contract_incomplete_empty',
    record.arrivalSequence
  );
}

function failedModelProgressKind(record) {
  if (!record.responseStarted) return 'model_response_failed_upstream_transport';
  if (record.responseStatus === 401 || record.responseStatus === 403) {
    return 'model_response_failed_authentication';
  }
  if (record.responseStatus === 429) return 'model_response_failed_rate_limited';
  if (record.responseStatus >= 400 && record.responseStatus < 500) {
    return 'model_response_failed_client';
  }
  if (record.responseStatus >= 500 && record.responseStatus < 600) {
    return 'model_response_failed_server';
  }
  if (!record.responseEndedSuccessfully) {
    if (record.streamIncompleteOrigin === 'agent_closed') {
      return 'model_response_failed_stream_incomplete_agent_closed';
    }
    if (record.streamIncompleteOrigin === 'provider_error') {
      return 'model_response_failed_stream_incomplete_provider_error';
    }
    if (record.streamIncompleteOrigin === 'provider_closed') {
      return 'model_response_failed_stream_incomplete_provider_closed';
    }
    return 'model_response_failed_stream_incomplete_unclassified';
  }
  if (
    record.claudeStreamErrorObserved ||
    ['failed', 'incomplete', 'error'].includes(record.codexTerminalOutcome)
  ) {
    return 'model_response_failed_provider_stream';
  }
  if (
    !record.responseModelObserved ||
    (modelObservationProvider === 'codex' && !record.codexTerminalResponseObserved)
  ) {
    return 'model_response_failed_contract_incomplete';
  }
  return 'model_response_failed_other';
}

function finishModelProgress(record) {
  if (record.surface !== 'model' || !record.progressAdmitted || record.progressTerminal) {
    return;
  }
  record.progressTerminal = true;
  let kind = failedModelProgressKind(record);
  if (attemptState === 'revoking') {
    kind = 'model_response_cancelled';
  } else if (
    record.responseEndedSuccessfully &&
    record.responseStatus >= 200 && record.responseStatus < 300 &&
    record.responseModelObserved && !record.claudeStreamErrorObserved &&
    (modelObservationProvider !== 'codex' || record.codexTerminalResponseObserved) &&
    !['failed', 'incomplete', 'error'].includes(record.codexTerminalOutcome)
  ) {
    kind = 'model_response_completed';
  }
  recordModelProgress(record.segment, kind, record.arrivalSequence);
}

function observeModelResponseActivity(record) {
  const observedAt = performance.now();
  if (
    record.progressResponseActivityAt === null ||
    observedAt - record.progressResponseActivityAt >= 10000
  ) {
    record.progressResponseActivityAt = observedAt;
    recordModelProgress(
      record.segment,
      'model_response_activity',
      record.arrivalSequence
    );
  }
}

function openBootstrapSegment(policy) {
  const activatedAt = performance.now();
  return {
    policy,
    oauth: openSurfaceLedger('oauth', oauthRoutes, {
      allowed_routes: policy.allowed_oauth_routes,
      max_provider_requests_per_attempt: policy.max_provider_requests,
      max_concurrent_provider_requests: policy.max_concurrent_provider_requests,
      rate: policy.rate,
    }, activatedAt),
    oauthCancellationInitiatedRequestCount: 0,
    oauthCancelledRequestCount: 0,
    cancellationComplete: false,
    drainObserved: false,
    quiescenceObserved: false,
    sealed: false,
  };
}

function addStatus(ledger, status) {
  ledger.statuses.set(status, (ledger.statuses.get(status) || 0) + 1);
}

function addLatency(ledger, startedAt) {
  const elapsed = Math.min(86400000, Math.max(0, Math.ceil(performance.now() - startedAt)));
  ledger.latencyCount += 1;
  ledger.latencyMinimum = ledger.latencyMinimum === null
    ? elapsed : Math.min(ledger.latencyMinimum, elapsed);
  ledger.latencyMaximum = Math.max(ledger.latencyMaximum, elapsed);
  ledger.latencyTotal += elapsed;
}

function denialKey(category, route, status) {
  return `${category}\0${route === null ? '' : route.method}\0` +
    `${route === null ? '' : route.target}\0${status}`;
}

function recordDenial(ledger, route, category, status, startedAt) {
  ledger.receivedRequestCount += 1;
  ledger.deniedRequestCount += 1;
  if (route !== null) {
    const statistics = ledger.routeStatistics.get(routeKey(route.method, route.target));
    statistics.received_request_count += 1;
    statistics.denied_request_count += 1;
  }
  const exactRoute = route === null ? null : policyRoute(ledger.surface, route);
  const key = denialKey(category, exactRoute, status);
  const existing = ledger.denials.get(key);
  if (existing === undefined) {
    ledger.denials.set(key, {
      category,
      declared_route: exactRoute,
      response_status_code: status,
      count: 1,
    });
  } else {
    existing.count += 1;
  }
  if (category === 'attempt_request_limit') ledger.requestLimitDeniedCount += 1;
  if (category === 'concurrency_limit') ledger.concurrencyLimitDeniedCount += 1;
  if (category === 'rate_limit') ledger.rateLimitDeniedCount += 1;
  addStatus(ledger, status);
  addLatency(ledger, startedAt);
}

function currentRateWindow(ledger) {
  return Math.floor(
    Math.max(0, performance.now() - ledger.activatedAt) /
    (ledger.policy.rate.window_seconds * 1000)
  );
}

function refreshRateWindow(ledger) {
  const index = currentRateWindow(ledger);
  if (index !== ledger.rateWindowIndex) {
    ledger.rateWindowIndex = index;
    ledger.rateWindowCount = 0;
  }
}

function admissionDenial(ledger) {
  refreshRateWindow(ledger);
  if (
    ledger.providerRequestCount + ledger.pendingRequestCount >=
    ledger.policy.max_provider_requests_per_attempt
  ) {
    return 'attempt_request_limit';
  }
  if (
    ledger.activeRequestCount + ledger.pendingRequestCount >=
    ledger.policy.max_concurrent_provider_requests
  ) {
    return 'concurrency_limit';
  }
  if (
    ledger.rateWindowCount + ledger.pendingRequestCount >=
    ledger.policy.rate.max_provider_requests
  ) {
    return 'rate_limit';
  }
  return null;
}

function recordProviderAdmission(ledger, route) {
  ledger.receivedRequestCount += 1;
  ledger.providerRequestCount += 1;
  ledger.activeRequestCount += 1;
  ledger.rateWindowCount += 1;
  ledger.maximumConcurrent = Math.max(ledger.maximumConcurrent, ledger.activeRequestCount);
  ledger.maximumRateWindowCount = Math.max(
    ledger.maximumRateWindowCount, ledger.rateWindowCount
  );
  const statistics = ledger.routeStatistics.get(routeKey(route.method, route.target));
  statistics.received_request_count += 1;
  statistics.provider_request_count += 1;
}

function finishActiveRequest(record, status, providerStatus) {
  if (record.finished) return;
  record.finished = true;
  if (record.pending) {
    record.pending = false;
    record.ledger.pendingRequestCount -= 1;
  }
  if (record.forwarded) {
    if (status === null) record.ledger.requestsWithoutStatusCount += 1;
    else addStatus(record.ledger, status);
    if (providerStatus === 429) record.ledger.provider429Count += 1;
    addLatency(record.ledger, record.startedAt);
    record.ledger.activeRequestCount -= 1;
  }
  if (
    record.requestObservationBuffer !== undefined &&
    record.requestObservationBuffer !== null
  ) {
    record.requestObservationBuffer.fill(0);
    record.requestObservationBuffer = null;
  }
  if (record.forwardingBuffer !== undefined && record.forwardingBuffer !== null) {
    record.forwardingBuffer.fill(0);
    record.forwardingBuffer = null;
  }
  finishModelProgress(record);
  if (record.usageBuffer !== undefined) record.usageBuffer = '';
  activeRequests.delete(record.requestId);
}

function writeHttpDenial(response, status) {
  if (response.destroyed || response.writableEnded) return;
  response.writeHead(status, {
    'content-length': '0',
    'connection': 'close',
    'x-agent-memory-lab-gateway-state': 'denied',
  });
  response.end();
}

function writeConnectDenial(socket, status) {
  if (socket.destroyed) return;
  const phrase = status === 404 ? 'Not Found' :
    status === 429 ? 'Too Many Requests' : 'Forbidden';
  socket.once('error', () => {
    if (!socket.destroyed) socket.destroy();
  });
  socket.end(
    `HTTP/1.1 ${status} ${phrase}\r\n` +
    'content-length: 0\r\nconnection: close\r\n' +
    'x-agent-memory-lab-gateway-state: denied\r\n\r\n'
  );
}

function findRoute(routes, method, target) {
  return routes.find(route => route.method === method && route.target === target) || null;
}

function isLocalCodexCatalogRoute(route) {
  return modelObservationProvider === 'codex' &&
    route.method === 'GET' && route.target === CODEX_LOCAL_CATALOG_TARGET;
}

function codexCatalogRequestHasBody(request) {
  const contentLength = request.headers['content-length'];
  return request.headers['transfer-encoding'] !== undefined ||
    (contentLength !== undefined && contentLength !== '0');
}

function writeLocalCodexCatalogFallback(response) {
  if (response.destroyed || response.writableEnded) return;
  response.writeHead(404, {
    'content-length': '0',
    'connection': 'close',
  });
  response.end();
}

function attemptLedger(surface) {
  return currentAttemptSegment === null ? null : currentAttemptSegment[surface];
}

function selectOauthContext() {
  if (bootstrapState === 'bootstrap' || bootstrapState === 'bootstrap_revoking') {
    return {
      active: bootstrapState === 'bootstrap',
      segment: bootstrapSegment,
      ledger: bootstrapSegment === null ? null : bootstrapSegment.oauth,
    };
  }
  return {
    active: attemptState === 'active',
    segment: currentAttemptSegment,
    ledger: attemptLedger('oauth'),
  };
}

function withoutHopByHopHeaders(headers) {
  const result = {...headers};
  const connection = result.connection;
  if (typeof connection === 'string') {
    for (const name of connection.split(',')) delete result[name.trim().toLowerCase()];
  }
  for (const name of [
    'connection', 'proxy-connection', 'keep-alive', 'upgrade',
    'transfer-encoding', 'te', 'trailer',
  ]) delete result[name];
  return result;
}

function requestHeadersForUpstream(headers, authority, contentLength) {
  const result = withoutHopByHopHeaders(headers);
  delete result['proxy-authorization'];
  delete result.host;
  result.host = authority.slice(0, -4);
  result['accept-encoding'] = 'identity';
  result['content-length'] = String(contentLength);
  return result;
}

function responseHeadersForAgent(headers) {
  const result = withoutHopByHopHeaders(headers);
  delete result['proxy-authenticate'];
  return result;
}

function hasOwn(value, name) {
  return value !== null && typeof value === 'object' && !Array.isArray(value) &&
    Object.prototype.hasOwnProperty.call(value, name);
}

function declaredParameterMap(runtime) {
  return new Map(runtime.model_request_parameters.map(parameter => [parameter.name, parameter]));
}

function parsePythonHexFloat(value) {
  if (typeof value !== 'string') return null;
  const matched = /^(-)?0x([01])\.([0-9a-f]{1,13})p([+-]\d+)$/.exec(value);
  if (matched === null) return null;
  const fraction = Number.parseInt(matched[3], 16) / (16 ** matched[3].length);
  const magnitude = (Number(matched[2]) + fraction) * (2 ** Number(matched[4]));
  const parsed = matched[1] === '-' ? -magnitude : magnitude;
  return Number.isFinite(parsed) ? parsed : null;
}

function parameterValueMatches(parameter, observed) {
  if (parameter.value_type === 'string') {
    return typeof observed === 'string' && observed === parameter.value;
  }
  if (parameter.value_type === 'boolean') {
    return typeof observed === 'boolean' && observed === parameter.value;
  }
  if (parameter.value_type === 'integer') {
    return Number.isSafeInteger(observed) && String(observed) === parameter.value;
  }
  if (parameter.value_type === 'float') {
    const expected = parsePythonHexFloat(parameter.value);
    return typeof observed === 'number' && Number.isFinite(observed) &&
      expected !== null && Object.is(observed, expected);
  }
  return false;
}

function validateKnownParameter(parameters, name, present, observed) {
  const declared = parameters.get(name);
  if (declared === undefined) return !present;
  return present && parameterValueMatches(declared, observed);
}

function observedParameterAtPath(payload, path) {
  let current = payload;
  for (let index = 0; index < path.length; index += 1) {
    if (
      current === null ||
      typeof current !== 'object' ||
      Array.isArray(current)
    ) return {valid: false, present: false, value: undefined};
    const component = path[index];
    if (!hasOwn(current, component)) {
      return {valid: true, present: false, value: undefined};
    }
    current = current[component];
  }
  return {valid: true, present: true, value: current};
}

function validateModelRequestEnvelope(payload, runtime) {
  if (payload === null || typeof payload !== 'object' || Array.isArray(payload) ||
      !hasOwn(payload, 'model') || typeof payload.model !== 'string' ||
      payload.model !== runtime.requested_model_id) return false;
  const parameters = declaredParameterMap(runtime);
  const specs = MODEL_RUNTIME_PARAMETER_SPECS[modelObservationProvider];
  if (!Array.isArray(specs)) return false;
  if (!specs.every(spec => {
    const observed = observedParameterAtPath(payload, spec.path);
    return observed.valid && validateKnownParameter(
      parameters,
      spec.name,
      observed.present,
      observed.value
    );
  })) return false;
  const thinkingType = observedParameterAtPath(
    payload,
    ['thinking', 'type']
  );
  if (!thinkingType.valid) return false;
  if (parameters.has('thinking_budget_tokens')) {
    return modelObservationProvider === 'claude_code' &&
      exactKeys(payload.thinking, ['budget_tokens', 'type']) &&
      thinkingType.present && thinkingType.value === 'enabled';
  }
  return !thinkingType.present;
}

function rejectModelRequestEnvelope(record, response, route, status) {
  recordDenial(
    record.ledger,
    route,
    'model_runtime_mismatch',
    status,
    record.startedAt
  );
  writeHttpDenial(response, status);
  finishActiveRequest(record, null, null);
}

function forwardValidatedModelRequest(record, request, response, route) {
  const authority = modelUpstreamAuthorities[0];
  const host = authority.slice(0, -4);
  let upstream;
  try {
    upstream = https.request({
      protocol: 'https:', hostname: host, port: 443, servername: host,
      method: request.method, path: request.url,
      headers: requestHeadersForUpstream(
        request.headers,
        authority,
        record.forwardingBuffer.length
      ),
    });
  } catch (_error) {
    if (!response.destroyed && !response.headersSent) {
      response.writeHead(502, {'content-length': '0', 'connection': 'close'});
      response.end();
    }
    finishActiveRequest(record, 502, null);
    return;
  }
  record.upstreamRequest = upstream;
  upstream.on('response', providerResponse => {
    record.responseStarted = true;
    record.providerResponse = providerResponse;
    const status = safeNonNegativeInteger(providerResponse.statusCode, 599)
      ? providerResponse.statusCode : 502;
    record.responseStatus = status;
    recordModelProgress(record.segment, 'model_response_started', record.arrivalSequence);
    record.responseModelRequired = status >= 200 && status < 300;
    const headers = responseHeadersForAgent(providerResponse.headers);
    if (!response.destroyed) response.writeHead(status, headers);
    providerResponse.on('data', chunk => {
      if (chunk.length > 0) record.responsePayloadObserved = true;
      observeModelResponseActivity(record);
      consumeModelResponseChunk(record, chunk);
    });
    providerResponse.on('end', () => {
      consumeModelResponseChunk(record, Buffer.from('\n\n'), true);
      observeContractIncompleteSubtype(record);
      if (
        modelObservationProvider === 'claude_code' &&
        record.responseModelRequired &&
        !record.responseModelObserved &&
        !record.claudeStreamErrorObserved
      ) poisonModelObservation(record.segment, 'response_model_missing');
      if (
        modelObservationProvider === 'claude_code' &&
        record.responseModelRequired &&
        record.responseModelObserved &&
        !record.claudeStreamErrorObserved &&
        !record.claudeTerminalResponseObserved
      ) poisonModelObservation(record.segment, 'response_stream_incomplete');
      if (!response.destroyed && !response.writableEnded) response.end();
      record.responseEndedSuccessfully = true;
      finishActiveRequest(record, status, status);
    });
    providerResponse.on('error', error => {
      observeProviderTransportFailure(record, error);
      if (attemptState === 'revoking') {
        finishActiveRequest(record, status, status);
        return;
      }
      const terminalResponseObserved = (
        modelObservationProvider === 'claude_code' &&
        record.responseModelRequired &&
        record.claudeTerminalResponseObserved
      ) || (
        modelObservationProvider === 'codex' &&
        record.responseModelRequired &&
        record.codexTerminalResponseObserved
      );
      if (!terminalResponseObserved || record.segment.modelObservationPoisoned) {
        if (record.streamIncompleteOrigin === null) {
          record.streamIncompleteOrigin = 'provider_error';
        }
        poisonModelObservation(record.segment, 'response_stream_incomplete');
        if (!response.destroyed) response.destroy();
      } else {
        record.responseEndedSuccessfully = true;
        if (!response.destroyed && !response.writableEnded) response.end();
      }
      finishActiveRequest(record, status, status);
    });
    providerResponse.on('close', () => {
      if (!record.finished) {
        if (attemptState === 'revoking') {
          finishActiveRequest(record, status, status);
          return;
        }
        const terminalResponseObserved = (
          modelObservationProvider === 'claude_code' &&
          record.responseModelRequired &&
          record.claudeTerminalResponseObserved
        ) || (
          modelObservationProvider === 'codex' &&
          record.responseModelRequired &&
          record.codexTerminalResponseObserved
        );
        if (!terminalResponseObserved || record.segment.modelObservationPoisoned) {
          if (record.streamIncompleteOrigin === null) {
            record.streamIncompleteOrigin = 'provider_closed';
          }
          poisonModelObservation(record.segment, 'response_stream_incomplete');
          finishActiveRequest(record, 499, status);
        } else {
          record.responseEndedSuccessfully = true;
          if (!response.destroyed && !response.writableEnded) response.end();
          finishActiveRequest(record, status, status);
        }
      }
    });
    providerResponse.pipe(response, {end: false});
  });
  upstream.on('error', error => {
    observeProviderTransportFailure(record, error);
    if (!record.responseStarted) {
      if (!response.destroyed && !response.headersSent) {
        response.writeHead(502, {'content-length': '0', 'connection': 'close'});
        response.end();
      }
      finishActiveRequest(record, 502, null);
    }
  });
  upstream.on('close', () => {
    if (!record.finished && !record.responseStarted) {
      finishActiveRequest(record, null, null);
    }
  });
  const forwardingBuffer = record.forwardingBuffer;
  upstream.end(forwardingBuffer, () => {
    if (record.forwardingBuffer !== null) {
      record.forwardingBuffer.fill(0);
      record.forwardingBuffer = null;
    }
  });
}

function forwardModelRequest(
  request,
  response,
  route,
  ledger,
  segment,
  startedAt,
  arrivalSequence,
  catalogFallbackRequestCountAtArrival
) {
  const denial = admissionDenial(ledger);
  if (denial !== null) {
    recordDenial(ledger, route, denial, 429, startedAt);
    request.resume();
    writeHttpDenial(response, 429);
    return;
  }
  const requestId = `model-${nextRequestId++}`;
  const record = {
    requestId, surface: 'model', segment, ledger, startedAt,
    finished: false, pending: true, forwarded: false,
    responseStarted: false, upstreamRequest: null, providerResponse: null,
    agentRequest: request, agentResponse: response,
    requestObservationBuffer: Buffer.alloc(MAX_MODEL_REQUEST_OBSERVATION_BYTES),
    requestObservationLength: 0, requestObservationOversize: false,
    forwardingBuffer: null, usageBuffer: '', usageSnapshot: emptyUsage(),
    responseModelObserved: false, responseModelRequired: false,
    claudeStreamErrorObserved: false, codexTerminalOutcome: null,
    claudeTerminalResponseObserved: false,
    codexTerminalResponseObserved: false,
    responseEndedSuccessfully: false, responseStatus: 0,
    streamIncompleteOrigin: null,
    responsePayloadObserved: false,
    providerTransportFailureObserved: false,
    contractIncompleteSubtypeObserved: false,
    progressAdmitted: false, progressTerminal: false,
    progressResponseActivityAt: null,
    codexResponseUtf8Decoder: new TextDecoder('utf-8', {fatal: true}),
    codexSseLineMode: 'prefix', codexSseLinePrefix: '',
    codexSseLinePreview: '', codexJsonObserver: null,
    arrivalSequence,
    catalogFallbackRequestCountAtArrival,
  };
  ledger.pendingRequestCount += 1;
  activeRequests.set(requestId, record);
  request.on('data', chunk => {
    if (record.finished || record.requestObservationOversize) return;
    if (
      record.requestObservationLength + chunk.length >
      MAX_MODEL_REQUEST_OBSERVATION_BYTES
    ) {
      record.requestObservationOversize = true;
      return;
    }
    chunk.copy(
      record.requestObservationBuffer,
      record.requestObservationLength
    );
    record.requestObservationLength += chunk.length;
  });
  const incomplete = () => {
    if (record.finished) return;
    if (attemptState === 'revoking') {
      finishActiveRequest(record, null, null);
      return;
    }
    rejectModelRequestEnvelope(record, response, route, 400);
  };
  request.on('aborted', incomplete);
  request.on('error', incomplete);
  response.on('close', () => {
    if (record.finished) return;
    if (
      record.forwarded && record.responseStarted &&
      !record.responseEndedSuccessfully && record.streamIncompleteOrigin === null
    ) record.streamIncompleteOrigin = 'agent_closed';
    if (
      record.forwarded && record.responseStarted &&
      attemptState === 'active'
    ) {
      if (record.providerResponse !== null) {
        record.providerResponse.unpipe(response);
        record.providerResponse.resume();
      }
      return;
    }
    if (record.upstreamRequest !== null) record.upstreamRequest.destroy();
    if (record.providerResponse !== null) record.providerResponse.destroy();
    if (!record.forwarded && attemptState !== 'revoking') {
      poisonModelObservation(record.segment, 'model_observation_poisoned');
    }
    finishActiveRequest(
      record,
      record.forwarded ? (record.responseStarted ? 499 : 502) : null,
      null
    );
  });
  request.on('end', () => {
    if (record.finished) return;
    if (record.requestObservationOversize) {
      rejectModelRequestEnvelope(record, response, route, 413);
      return;
    }
    let envelope;
    try {
      const bounded = record.requestObservationBuffer.subarray(
        0,
        record.requestObservationLength
      );
      envelope = JSON.parse(utf8.decode(bounded));
    } catch (_error) {
      rejectModelRequestEnvelope(record, response, route, 400);
      return;
    }
    if (!validateModelRequestEnvelope(envelope, segment.modelRuntime)) {
      rejectModelRequestEnvelope(record, response, route, 400);
      return;
    }
    record.forwardingBuffer = Buffer.from(JSON.stringify(envelope), 'utf8');
    if (record.forwardingBuffer.length > MAX_MODEL_REQUEST_OBSERVATION_BYTES) {
      rejectModelRequestEnvelope(record, response, route, 413);
      return;
    }
    record.requestObservationBuffer.fill(0);
    record.requestObservationBuffer = null;
    record.pending = false;
    ledger.pendingRequestCount -= 1;
    recordProviderAdmission(ledger, route);
    record.forwarded = true;
    record.progressAdmitted = true;
    recordModelProgress(segment, 'model_request_admitted', record.arrivalSequence);
    segment.admittedModelInferenceRequestArrivals.push({
      arrivalSequence: record.arrivalSequence,
      catalogFallbackRequestCountAtArrival:
        record.catalogFallbackRequestCountAtArrival,
    });
    segment.requestEnvelopeObservedCount += 1;
    segment.requestedModelObservedCount += 1;
    segment.inferenceParameterCompleteCount += 1;
    forwardValidatedModelRequest(record, request, response, route);
  });
}

function usageValue(value) {
  return safeNonNegativeInteger(value, 1000000000000) ? value : 0;
}

function extractUsageSnapshot(payload) {
  if (payload === null || typeof payload !== 'object' || Array.isArray(payload)) return null;
  let usage = null;
  if (payload.type === 'message_start' && payload.message && payload.message.usage) {
    usage = payload.message.usage;
  } else if (payload.type === 'message_delta' && payload.usage) {
    usage = payload.usage;
  } else if (payload.type === 'response.completed' && payload.response &&
             payload.response.usage) {
    usage = payload.response.usage;
  } else if (payload.response && payload.response.status === 'completed' &&
             payload.response.usage) {
    usage = payload.response.usage;
  }
  if (usage === null || typeof usage !== 'object' || Array.isArray(usage)) return null;
  const details = usage.input_tokens_details && typeof usage.input_tokens_details === 'object'
    ? usage.input_tokens_details : {};
  return {
    input_tokens: usageValue(usage.input_tokens),
    output_tokens: usageValue(usage.output_tokens),
    cache_read_input_tokens: Math.max(
      usageValue(usage.cache_read_input_tokens), usageValue(details.cached_tokens)
    ),
    cache_creation_input_tokens: usageValue(usage.cache_creation_input_tokens),
  };
}

function poisonModelObservation(segment, reason) {
  segment.modelObservationPoisoned = true;
  if (segment.modelObservationFailureReason === null) {
    segment.modelObservationFailureReason = reason;
  }
}

const CODEX_SELECTED_SCALAR_PATHS = new Set([
  ['type'],
  ['response', 'model'],
  ['response', 'status'],
  ['response', 'usage', 'input_tokens'],
  ['response', 'usage', 'output_tokens'],
  ['response', 'usage', 'cache_read_input_tokens'],
  ['response', 'usage', 'cache_creation_input_tokens'],
  ['response', 'usage', 'input_tokens_details', 'cached_tokens'],
].map(jsonPathKey));
const CODEX_SELECTED_CONTAINER_PATHS = new Set([
  ['response'],
  ['response', 'usage'],
  ['response', 'usage', 'input_tokens_details'],
].map(jsonPathKey));

function jsonPathKey(path) {
  return JSON.stringify(path);
}

const CODEX_PATHS = Object.freeze({
  type: jsonPathKey(['type']),
  response: jsonPathKey(['response']),
  responseModel: jsonPathKey(['response', 'model']),
  responseStatus: jsonPathKey(['response', 'status']),
  responseUsage: jsonPathKey(['response', 'usage']),
  responseUsageDetails: jsonPathKey(['response', 'usage', 'input_tokens_details']),
  responseCachedTokens: jsonPathKey([
    'response', 'usage', 'input_tokens_details', 'cached_tokens',
  ]),
});

function openCodexJsonObserver() {
  return {
    stack: [],
    rootStarted: false,
    rootComplete: false,
    token: null,
    invalid: false,
    selectedScalars: new Map(),
    selectedContainers: new Map(),
    oversizedKeyCount: 0,
  };
}

function invalidateCodexJson(observer) {
  observer.invalid = true;
  observer.token = null;
}

function recordCodexSelectedContainer(observer, path, kind) {
  const key = jsonPathKey(path);
  if (!CODEX_SELECTED_CONTAINER_PATHS.has(key)) return;
  if (observer.selectedContainers.has(key)) {
    invalidateCodexJson(observer);
    return;
  }
  observer.selectedContainers.set(key, kind);
}

function recordCodexSelectedScalar(observer, path, value) {
  const key = jsonPathKey(path);
  if (!CODEX_SELECTED_SCALAR_PATHS.has(key)) return;
  if (observer.selectedScalars.has(key)) {
    invalidateCodexJson(observer);
    return;
  }
  observer.selectedScalars.set(key, value);
}

function codexValuePath(observer) {
  if (observer.stack.length === 0) return [];
  const frame = observer.stack[observer.stack.length - 1];
  if (frame.kind === 'object') return [...frame.path, frame.key];
  return [...frame.path, String(frame.index)];
}

function markCodexValueStarted(observer) {
  if (observer.stack.length === 0) {
    if (observer.rootStarted) {
      invalidateCodexJson(observer);
      return false;
    }
    observer.rootStarted = true;
    return true;
  }
  const frame = observer.stack[observer.stack.length - 1];
  if (frame.kind === 'object') {
    if (frame.state !== 'value') {
      invalidateCodexJson(observer);
      return false;
    }
    frame.state = 'comma_or_end';
    return true;
  }
  if (!['value_or_end', 'value'].includes(frame.state)) {
    invalidateCodexJson(observer);
    return false;
  }
  frame.state = 'comma_or_end';
  frame.index += 1;
  return true;
}

function finishCodexRootScalar(observer) {
  if (observer.stack.length === 0) observer.rootComplete = true;
}

function startCodexJsonString(observer, role, path) {
  const key = path === null ? null : jsonPathKey(path);
  observer.token = {
    kind: 'string',
    role,
    path,
    capture: role === 'key' || CODEX_SELECTED_SCALAR_PATHS.has(key),
    captureRequired: role !== 'key' && CODEX_SELECTED_SCALAR_PATHS.has(key),
    raw: '"',
    escaped: false,
    unicodeRemaining: 0,
    oversizedKey: false,
  };
}

function finishCodexJsonString(observer) {
  const token = observer.token;
  let value = null;
  if (token.capture) {
    try {
      value = JSON.parse(`${token.raw}"`);
    } catch (_error) {
      invalidateCodexJson(observer);
      return;
    }
  }
  observer.token = null;
  if (token.role === 'key') {
    const frame = observer.stack[observer.stack.length - 1];
    if (frame === undefined || frame.kind !== 'object' ||
        !['key_or_end', 'key'].includes(frame.state)) {
      invalidateCodexJson(observer);
      return;
    }
    frame.key = token.oversizedKey
      ? `__oversized_ignored_key_${observer.oversizedKeyCount++}` : value;
    frame.state = 'colon';
    return;
  }
  recordCodexSelectedScalar(observer, token.path, value);
  finishCodexRootScalar(observer);
}

function consumeCodexJsonStringCharacter(observer, character) {
  const token = observer.token;
  if (token.unicodeRemaining > 0) {
    if (!/[0-9a-fA-F]/.test(character)) {
      invalidateCodexJson(observer);
      return;
    }
    if (token.capture) token.raw += character;
    token.unicodeRemaining -= 1;
    if (token.unicodeRemaining === 0) token.escaped = false;
    return;
  }
  if (token.escaped) {
    if (!['"', '\\', '/', 'b', 'f', 'n', 'r', 't', 'u'].includes(character)) {
      invalidateCodexJson(observer);
      return;
    }
    if (token.capture) token.raw += character;
    if (character === 'u') token.unicodeRemaining = 4;
    else token.escaped = false;
    return;
  }
  if (character === '"') {
    finishCodexJsonString(observer);
    return;
  }
  if (character === '\\') {
    if (token.capture) token.raw += character;
    token.escaped = true;
    return;
  }
  if (character.charCodeAt(0) < 0x20) {
    invalidateCodexJson(observer);
    return;
  }
  if (!token.capture) return;
  token.raw += character;
  if (Buffer.byteLength(token.raw, 'utf8') <= MAX_SELECTED_JSON_STRING_BYTES) return;
  if (token.captureRequired) {
    invalidateCodexJson(observer);
    return;
  }
  token.capture = false;
  token.raw = '';
  token.oversizedKey = true;
}

function finishCodexJsonScalarToken(observer) {
  const token = observer.token;
  let value;
  try {
    value = JSON.parse(token.raw);
  } catch (_error) {
    invalidateCodexJson(observer);
    return;
  }
  if (token.kind === 'number' &&
      (typeof value !== 'number' || !Number.isFinite(value))) {
    invalidateCodexJson(observer);
    return;
  }
  observer.token = null;
  recordCodexSelectedScalar(observer, token.path, value);
  finishCodexRootScalar(observer);
}

function startCodexJsonValue(observer, character) {
  const path = codexValuePath(observer);
  if (!markCodexValueStarted(observer)) return;
  if (character === '{' || character === '[') {
    const kind = character === '{' ? 'object' : 'array';
    recordCodexSelectedContainer(observer, path, kind);
    if (observer.invalid) return;
    if (observer.stack.length >= MAX_JSON_NESTING_DEPTH) {
      invalidateCodexJson(observer);
      return;
    }
    observer.stack.push({
      kind,
      path,
      state: kind === 'object' ? 'key_or_end' : 'value_or_end',
      key: null,
      index: 0,
    });
    return;
  }
  if (character === '"') {
    startCodexJsonString(observer, 'value', path);
    return;
  }
  if (character === '-' || /[0-9]/.test(character)) {
    observer.token = {kind: 'number', path, raw: character};
    return;
  }
  if (['t', 'f', 'n'].includes(character)) {
    observer.token = {kind: 'literal', path, raw: character};
    return;
  }
  invalidateCodexJson(observer);
}

function closeCodexJsonContainer(observer, character) {
  const frame = observer.stack[observer.stack.length - 1];
  const expected = frame.kind === 'object' ? '}' : ']';
  const closable = frame.kind === 'object'
    ? ['key_or_end', 'comma_or_end'].includes(frame.state)
    : ['value_or_end', 'comma_or_end'].includes(frame.state);
  if (character !== expected || !closable) {
    invalidateCodexJson(observer);
    return;
  }
  observer.stack.pop();
  if (observer.stack.length === 0) observer.rootComplete = true;
}

function consumeCodexJsonCharacter(observer, character) {
  if (observer.invalid) return;
  let reprocess = true;
  while (reprocess && !observer.invalid) {
    reprocess = false;
    if (observer.token !== null) {
      if (observer.token.kind === 'string') {
        consumeCodexJsonStringCharacter(observer, character);
        return;
      }
      const tokenCharacter = observer.token.kind === 'number'
        ? /[0-9eE+.-]/.test(character)
        : /[a-z]/.test(character);
      if (tokenCharacter) {
        observer.token.raw += character;
        if (Buffer.byteLength(observer.token.raw, 'utf8') > MAX_JSON_NUMBER_BYTES) {
          invalidateCodexJson(observer);
        }
        return;
      }
      finishCodexJsonScalarToken(observer);
      reprocess = true;
      continue;
    }
    if (' \t\r\n'.includes(character)) return;
    if (observer.rootComplete) {
      invalidateCodexJson(observer);
      return;
    }
    if (observer.stack.length === 0) {
      startCodexJsonValue(observer, character);
      return;
    }
    const frame = observer.stack[observer.stack.length - 1];
    if (frame.kind === 'object') {
      if (frame.state === 'key_or_end' || frame.state === 'key') {
        if (character === '}' && frame.state === 'key_or_end') {
          closeCodexJsonContainer(observer, character);
        } else if (character === '"') {
          startCodexJsonString(observer, 'key', null);
        } else {
          invalidateCodexJson(observer);
        }
        return;
      }
      if (frame.state === 'colon') {
        if (character !== ':') invalidateCodexJson(observer);
        else frame.state = 'value';
        return;
      }
      if (frame.state === 'value') {
        startCodexJsonValue(observer, character);
        return;
      }
      if (frame.state === 'comma_or_end') {
        if (character === ',') {
          frame.state = 'key';
          frame.key = null;
        } else {
          closeCodexJsonContainer(observer, character);
        }
        return;
      }
    } else {
      if (frame.state === 'value_or_end' || frame.state === 'value') {
        if (character === ']' && frame.state === 'value_or_end') {
          closeCodexJsonContainer(observer, character);
        } else {
          startCodexJsonValue(observer, character);
        }
        return;
      }
      if (frame.state === 'comma_or_end') {
        if (character === ',') frame.state = 'value';
        else closeCodexJsonContainer(observer, character);
        return;
      }
    }
    invalidateCodexJson(observer);
  }
}

function finishCodexJsonObserver(observer) {
  if (observer.invalid) return null;
  if (observer.token !== null) {
    if (observer.token.kind === 'string') return null;
    finishCodexJsonScalarToken(observer);
  }
  if (observer.invalid || observer.stack.length !== 0 || !observer.rootComplete) return null;
  const scalars = observer.selectedScalars;
  const containers = observer.selectedContainers;
  const payload = {};
  if (scalars.has(CODEX_PATHS.type)) payload.type = scalars.get(CODEX_PATHS.type);
  if (containers.get(CODEX_PATHS.response) === 'object') {
    payload.response = {};
    if (scalars.has(CODEX_PATHS.responseModel)) {
      payload.response.model = scalars.get(CODEX_PATHS.responseModel);
    }
    if (scalars.has(CODEX_PATHS.responseStatus)) {
      payload.response.status = scalars.get(CODEX_PATHS.responseStatus);
    }
    if (containers.get(CODEX_PATHS.responseUsage) === 'object') {
      payload.response.usage = {};
      for (const name of [
        'input_tokens', 'output_tokens', 'cache_read_input_tokens',
        'cache_creation_input_tokens',
      ]) {
        const key = jsonPathKey(['response', 'usage', name]);
        if (scalars.has(key)) payload.response.usage[name] = scalars.get(key);
      }
      if (containers.get(CODEX_PATHS.responseUsageDetails) === 'object') {
        const key = CODEX_PATHS.responseCachedTokens;
        payload.response.usage.input_tokens_details = {};
        if (scalars.has(key)) {
          payload.response.usage.input_tokens_details.cached_tokens = scalars.get(key);
        }
      }
    }
  }
  return payload;
}

function resetCodexSseLine(record) {
  record.codexSseLineMode = 'prefix';
  record.codexSseLinePrefix = '';
  record.codexSseLinePreview = '';
  record.codexJsonObserver = null;
}

function finishCodexSseLine(record) {
  if (record.codexSseLineMode === 'data') {
    const preview = record.codexSseLinePreview.trim();
    if (preview !== '' && preview !== '[DONE]') {
      const payload = finishCodexJsonObserver(record.codexJsonObserver);
      if (payload === null) {
        poisonModelObservation(record.segment, 'response_event_json_malformed');
      }
      else {
        const failureOutcome = payload.type === 'response.failed' ? 'failed'
          : payload.type === 'response.incomplete' ? 'incomplete'
          : payload.type === 'error' ? 'error' : null;
        if (failureOutcome !== null) {
          record.codexTerminalOutcome = failureOutcome;
          record.codexTerminalResponseObserved = false;
        }
        observeResponseModel(record, payload);
        const snapshot = extractUsageSnapshot(payload);
        if (snapshot !== null) recordUsageSnapshot(record, snapshot);
        if (
          payload.type === 'response.completed' &&
          payload.response !== null &&
          typeof payload.response === 'object' &&
          !Array.isArray(payload.response) &&
          payload.response.status === 'completed' &&
          payload.response.usage !== null &&
          typeof payload.response.usage === 'object' &&
          !Array.isArray(payload.response.usage) &&
          safeNonNegativeInteger(
            payload.response.usage.input_tokens,
            1000000000000
          ) &&
          safeNonNegativeInteger(
            payload.response.usage.output_tokens,
            1000000000000
          ) &&
          record.responseModelObserved &&
          snapshot !== null &&
          !record.segment.modelObservationPoisoned &&
          !['failed', 'incomplete', 'error'].includes(record.codexTerminalOutcome)
        ) {
          record.codexTerminalOutcome = 'completed';
          record.codexTerminalResponseObserved = true;
        }
      }
    }
  }
  resetCodexSseLine(record);
}

function consumeCodexSseText(record, text) {
  for (const character of text) {
    if (character === '\n') {
      finishCodexSseLine(record);
      continue;
    }
    if (record.codexSseLineMode === 'prefix') {
      record.codexSseLinePrefix += character;
      if ('data:'.startsWith(record.codexSseLinePrefix)) {
        if (record.codexSseLinePrefix === 'data:') {
          record.codexSseLineMode = 'data_start';
          record.codexJsonObserver = openCodexJsonObserver();
        }
      } else {
        record.codexSseLineMode = 'ignored';
        record.codexSseLinePrefix = '';
      }
      continue;
    }
    if (record.codexSseLineMode === 'ignored') continue;
    if (record.codexSseLineMode === 'data_start') {
      if (character === ' ') {
        record.codexSseLineMode = 'data';
        continue;
      }
      record.codexSseLineMode = 'data';
    }
    if (record.codexSseLinePreview.length < 16) {
      record.codexSseLinePreview += character;
    }
    consumeCodexJsonCharacter(record.codexJsonObserver, character);
  }
}

function recordUsageSnapshot(record, snapshot) {
  const delta = emptyUsage();
  let changed = false;
  for (const key of Object.keys(delta)) {
    const next = Math.max(record.usageSnapshot[key], snapshot[key]);
    delta[key] = next - record.usageSnapshot[key];
    record.usageSnapshot[key] = next;
    if (delta[key] > 0) changed = true;
  }
  if (!changed) return;
  for (const key of Object.keys(delta)) record.segment.modelUsage[key] += delta[key];
  record.segment.modelUsageEventCount += 1;
  if (attemptState !== 'active' || record.segment !== currentAttemptSegment) {
    record.segment.lateModelUsageEventCount += 1;
  }
}

function observeResponseModel(record, payload) {
  if (modelObservationProvider === 'claude_code') {
    if (!record.responseModelRequired) return;
    if (record.claudeStreamErrorObserved) {
      poisonModelObservation(record.segment, 'response_event_after_error_inexact');
      return;
    }
    if (payload.type === 'error') {
      if (
        payload.error === null ||
        typeof payload.error !== 'object' ||
        Array.isArray(payload.error) ||
        typeof payload.error.type !== 'string' ||
        payload.error.type.length === 0 ||
        record.responseModelObserved
      ) {
        poisonModelObservation(record.segment, 'response_error_envelope_inexact');
        return;
      }
      record.claudeStreamErrorObserved = true;
      record.segment.claudeStreamErrorResponseCount += 1;
      return;
    }
    if (payload.type === 'message_stop') {
      if (
        !exactKeys(payload, ['type']) ||
        !record.responseModelObserved ||
        record.claudeStreamErrorObserved ||
        record.claudeTerminalResponseObserved
      ) {
        poisonModelObservation(record.segment, 'response_event_malformed');
        return;
      }
      record.claudeTerminalResponseObserved = true;
      return;
    }
    if (payload.type !== 'message_start') return;
    if (record.responseModelObserved) {
      poisonModelObservation(record.segment, 'response_message_start_duplicate');
      return;
    }
    if (
      payload.message === null ||
      typeof payload.message !== 'object' ||
      Array.isArray(payload.message) ||
      typeof payload.message.model !== 'string'
    ) {
      poisonModelObservation(
        record.segment,
        'response_message_start_envelope_inexact'
      );
      return;
    }
    if (payload.message.model !== record.segment.modelRuntime.resolved_model_id) {
      poisonModelObservation(record.segment, 'response_model_identity_inexact');
      return;
    }
    record.responseModelObserved = true;
    record.segment.responseModelObservedCount += 1;
    return;
  }
  if (
    payload.response === null ||
    typeof payload.response !== 'object' ||
    Array.isArray(payload.response) ||
    !hasOwn(payload.response, 'model')
  ) return;
  if (
    typeof payload.response.model !== 'string' ||
    payload.response.model !== record.segment.modelRuntime.resolved_model_id
  ) {
    poisonModelObservation(record.segment, 'response_model_identity_inexact');
    return;
  }
  if (!record.responseModelObserved) {
    record.responseModelObserved = true;
    record.segment.responseModelObservedCount += 1;
  }
}

function consumeModelResponseChunk(record, chunk, final = false) {
  if (record.segment === null || record.segment.sealed) {
    unknownLateUsageEventCount += 1;
    usageAttributionPoisoned = true;
    return;
  }
  if (
    modelObservationProvider === 'claude_code' &&
    !record.responseModelRequired
  ) return;
  if (modelObservationProvider === 'codex') {
    let text;
    try {
      text = record.codexResponseUtf8Decoder.decode(chunk, {stream: !final});
    } catch (_error) {
      poisonModelObservation(record.segment, 'response_utf8_malformed');
      return;
    }
    consumeCodexSseText(record, text);
    return;
  }
  record.usageBuffer += chunk.toString('utf8');
  if (
    Buffer.byteLength(record.usageBuffer, 'utf8') >
    MAX_MODEL_RESPONSE_EVENT_BYTES
  ) {
    poisonModelObservation(record.segment, 'response_event_oversized');
    record.usageBuffer = '';
    return;
  }
  const lines = record.usageBuffer.split(/\r?\n/);
  record.usageBuffer = lines.pop();
  for (const line of lines) {
    if (!line.startsWith('data:')) continue;
    const raw = line.slice(5).trimStart();
    if (raw.length === 0 || raw === '[DONE]' || Buffer.byteLength(raw) > MAX_USAGE_LINE_BYTES) {
      continue;
    }
    try {
      const payload = JSON.parse(raw);
      observeResponseModel(record, payload);
      const snapshot = extractUsageSnapshot(payload);
      if (snapshot !== null) recordUsageSnapshot(record, snapshot);
    } catch (_error) {
      poisonModelObservation(record.segment, 'response_event_json_malformed');
    }
  }
}

const modelServer = http.createServer((request, response) => {
  const startedAt = performance.now();
  const route = findRoute(modelRoutes, request.method, request.url);
  const ledger = attemptLedger('model');
  if (route === null) {
    if (ledger !== null && !currentAttemptSegment.sealed) {
      recordDenial(ledger, null, 'route_not_declared', 404, startedAt);
    }
    request.resume();
    writeHttpDenial(response, 404);
    return;
  }
  if (attemptState !== 'active' || ledger === null || currentAttemptSegment.sealed) {
    if (ledger !== null && !currentAttemptSegment.sealed) {
      recordDenial(ledger, route, 'grant_not_active', 403, startedAt);
    }
    request.resume();
    writeHttpDenial(response, 403);
    return;
  }
  if (isLocalCodexCatalogRoute(route)) {
    request.resume();
    if (codexCatalogRequestHasBody(request)) {
      recordDenial(ledger, null, 'route_not_declared', 404, startedAt);
      writeHttpDenial(response, 404);
      return;
    }
    currentAttemptSegment.localCatalogFallbackRequestCount += 1;
    recordDenial(ledger, route, 'local_catalog_fallback', 404, startedAt);
    writeLocalCodexCatalogFallback(response);
    return;
  }
  const arrivalSequence =
    currentAttemptSegment.nextModelInferenceRequestArrivalSequence++;
  const catalogFallbackRequestCountAtArrival =
    currentAttemptSegment.localCatalogFallbackRequestCount;
  forwardModelRequest(
    request,
    response,
    route,
    ledger,
    currentAttemptSegment,
    startedAt,
    arrivalSequence,
    catalogFallbackRequestCountAtArrival
  );
});

function forwardOauthConnect(request, socket, head, route, context, startedAt) {
  const ledger = context.ledger;
  const denial = admissionDenial(ledger);
  if (denial !== null) {
    recordDenial(ledger, route, denial, 429, startedAt);
    writeConnectDenial(socket, 429);
    return;
  }
  recordProviderAdmission(ledger, route);
  const requestId = `oauth-${nextRequestId++}`;
  const host = route.target.slice(0, -4);
  const upstream = net.connect({host, port: 443});
  const record = {
    requestId, surface: 'oauth', segment: context.segment, ledger, startedAt,
    finished: false, pending: false, forwarded: true,
    responseStarted: false, clientSocket: socket, upstreamSocket: upstream,
  };
  activeRequests.set(requestId, record);
  socket.pause();
  upstream.once('connect', () => {
    record.responseStarted = true;
    if (socket.destroyed) {
      upstream.destroy();
      finishActiveRequest(record, 499, null);
      return;
    }
    socket.write('HTTP/1.1 200 Connection Established\r\nconnection: close\r\n\r\n');
    if (head.length > 0) upstream.write(head);
    socket.pipe(upstream);
    upstream.pipe(socket);
    socket.resume();
  });
  upstream.on('error', () => {
    if (!record.responseStarted) {
      if (!socket.destroyed) socket.end(
        'HTTP/1.1 502 Bad Gateway\r\ncontent-length: 0\r\nconnection: close\r\n\r\n'
      );
      finishActiveRequest(record, 502, null);
    }
  });
  const finish = () => {
    if (!socket.destroyed) socket.destroy();
    if (!upstream.destroyed) upstream.destroy();
    finishActiveRequest(record, record.responseStarted ? 200 : 502, null);
  };
  socket.on('error', finish);
  socket.on('close', finish);
  upstream.on('close', finish);
}

const oauthServer = http.createServer((request, response) => {
  request.resume();
  writeHttpDenial(response, 405);
});
oauthServer.on('connect', (request, socket, head) => {
  const startedAt = performance.now();
  const route = findRoute(oauthRoutes, 'CONNECT', request.url);
  const context = selectOauthContext();
  if (route === null) {
    if (context.ledger !== null && !context.segment.sealed) {
      recordDenial(context.ledger, null, 'route_not_declared', 404, startedAt);
    }
    writeConnectDenial(socket, 404);
    return;
  }
  if (!context.active || context.ledger === null || context.segment.sealed) {
    if (context.ledger !== null && !context.segment.sealed) {
      recordDenial(context.ledger, route, 'grant_not_active', 403, startedAt);
    }
    writeConnectDenial(socket, 403);
    return;
  }
  forwardOauthConnect(request, socket, head, route, context, startedAt);
});

function recordsForSegment(segment) {
  return [...activeRequests.values()].filter(record => record.segment === segment);
}

function activeRecordCount(segment, surface) {
  return recordsForSegment(segment).filter(record => record.surface === surface).length;
}

function initiateSegmentCancellation(segment) {
  for (const record of recordsForSegment(segment)) {
    if (record.surface === 'model') {
      if (record.upstreamRequest !== null) record.upstreamRequest.destroy();
      if (record.providerResponse !== null) record.providerResponse.destroy();
      if (!record.agentRequest.destroyed) record.agentRequest.destroy();
      if (!record.agentResponse.destroyed) record.agentResponse.destroy();
      const observedProviderStatus = record.responseStarted
        ? record.responseStatus : null;
      finishActiveRequest(
        record,
        record.forwarded ? observedProviderStatus : null,
        record.forwarded ? observedProviderStatus : null
      );
    } else {
      record.upstreamSocket.destroy();
      record.clientSocket.destroy();
      finishActiveRequest(record, record.responseStarted ? 200 : null, null);
    }
  }
}

function awaitSegmentQuiescence(segment, response, completed) {
  let responseClosed = false;
  response.once('close', () => { responseClosed = true; });
  function observe() {
    if (responseClosed) return;
    if (recordsForSegment(segment).length === 0) {
      completed();
    } else {
      setTimeout(observe, 1);
    }
  }
  observe();
}

function beginAttemptRevoke() {
  const segment = currentAttemptSegment;
  const modelActive = activeRecordCount(segment, 'model');
  const oauthActive = activeRecordCount(segment, 'oauth');
  attemptState = 'revoking';
  segment.modelCancellationInitiatedRequestCount = modelActive;
  segment.oauthCancellationInitiatedRequestCount = oauthActive;
  initiateSegmentCancellation(segment);
  return {
    model_active_request_count_at_revoke: modelActive,
    oauth_active_request_count_at_revoke: oauthActive,
    model_cancellation_initiated_request_count: modelActive,
    oauth_cancellation_initiated_request_count: oauthActive,
  };
}

function cancelAttemptInflight() {
  const segment = currentAttemptSegment;
  initiateSegmentCancellation(segment);
}

function completeAttemptCancellation() {
  const segment = currentAttemptSegment;
  segment.modelCancelledInflightRequestCount =
    segment.modelCancellationInitiatedRequestCount;
  segment.oauthCancelledInflightRequestCount =
    segment.oauthCancellationInitiatedRequestCount;
  segment.cancellationComplete =
    recordsForSegment(segment).length === 0;
  return segment.cancellationComplete;
}

function attemptDrainResponse() {
  const segment = currentAttemptSegment;
  if (!segment.cancellationComplete) return null;
  segment.drainObserved = recordsForSegment(segment).length === 0;
  return segment.drainObserved;
}

function limitVerdict(deniedCount, observed, limit) {
  if (observed > limit || (deniedCount > 0 && observed !== limit)) {
    return 'policy_violation';
  }
  return deniedCount > 0 ? 'limit_enforced' : 'within_declared_policy';
}

function surfaceEvidence(ledger) {
  const denials = [...ledger.denials.values()].sort((left, right) => {
    const leftRoute = left.declared_route;
    const rightRoute = right.declared_route;
    const leftKey = denialKey(left.category, leftRoute, left.response_status_code);
    const rightKey = denialKey(right.category, rightRoute, right.response_status_code);
    return leftKey.localeCompare(rightKey);
  });
  const statuses = [...ledger.statuses.entries()]
    .sort((left, right) => left[0] - right[0])
    .map(([status_code, count]) => ({status_code, count}));
  return {
    surface: ledger.surface,
    declared_routes: [...ledger.routeStatistics.values()].map(item => ({
      route: item.route,
      received_request_count: item.received_request_count,
      provider_request_count: item.provider_request_count,
      denied_request_count: item.denied_request_count,
    })),
    denials,
    status_counts: statuses,
    requests_without_status_count: ledger.requestsWithoutStatusCount,
    received_request_count: ledger.receivedRequestCount,
    provider_request_count: ledger.providerRequestCount,
    denied_request_count: ledger.deniedRequestCount,
    maximum_observed_concurrent_provider_requests: ledger.maximumConcurrent,
    maximum_observed_provider_requests_in_rate_window: ledger.maximumRateWindowCount,
    active_request_count_at_seal: ledger.activeRequestCount,
    provider_429_response_count: ledger.provider429Count,
    latency: {
      observed_request_count: ledger.latencyCount,
      minimum_milliseconds: ledger.latencyMinimum === null ? 0 : ledger.latencyMinimum,
      maximum_milliseconds: ledger.latencyMaximum,
      total_milliseconds: ledger.latencyTotal,
    },
    request_limit_verdict: limitVerdict(
      ledger.requestLimitDeniedCount,
      ledger.providerRequestCount,
      ledger.policy.max_provider_requests_per_attempt
    ),
    concurrency_limit_verdict: limitVerdict(
      ledger.concurrencyLimitDeniedCount,
      ledger.maximumConcurrent,
      ledger.policy.max_concurrent_provider_requests
    ),
    rate_limit_verdict: limitVerdict(
      ledger.rateLimitDeniedCount,
      ledger.maximumRateWindowCount,
      ledger.policy.rate.max_provider_requests
    ),
    monetary_budget_verdict: 'authorized_unlimited',
    token_budget_verdict: 'authorized_unlimited',
    raw_headers_persisted: false,
    raw_bodies_persisted: false,
    raw_authorization_material_persisted: false,
  };
}

function localCatalogFallbackCountsBeforeInferenceRequest(segment) {
  const ordered = [...segment.admittedModelInferenceRequestArrivals].sort(
    (left, right) => left.arrivalSequence - right.arrivalSequence
  );
  const result = [];
  let previousCatalogFallbackRequestCount = 0;
  for (const arrival of ordered) {
    if (
      !safeNonNegativeInteger(arrival.arrivalSequence) ||
      !safeNonNegativeInteger(
        arrival.catalogFallbackRequestCountAtArrival
      ) ||
      arrival.catalogFallbackRequestCountAtArrival <
        previousCatalogFallbackRequestCount
    ) return null;
    result.push(
      arrival.catalogFallbackRequestCountAtArrival -
        previousCatalogFallbackRequestCount
    );
    previousCatalogFallbackRequestCount =
      arrival.catalogFallbackRequestCountAtArrival;
  }
  return result;
}

function modelRuntimeObservationInexactReason(segment) {
  const inferenceCount = segment.model.providerRequestCount;
  const catalogCounts =
    localCatalogFallbackCountsBeforeInferenceRequest(segment);
  if (segment.modelObservationPoisoned) return 'model_observation_poisoned';
  if (
    catalogCounts === null ||
    catalogCounts.length !== inferenceCount ||
    catalogCounts.reduce(
      (total, count) => total + count,
      0
    ) >
    segment.localCatalogFallbackRequestCount
  ) return 'model_observation_catalog_accounting_inexact';
  if (
    modelObservationProvider !== 'codex' &&
    (
      segment.localCatalogFallbackRequestCount !== 0 ||
      catalogCounts.some(
        count => count !== 0
      )
    )
  ) return 'model_observation_unexpected_catalog_fallback';
  if (inferenceCount === 0) {
    return segment.requestEnvelopeObservedCount === 0 &&
      segment.requestedModelObservedCount === 0 &&
      segment.responseModelObservedCount === 0 &&
      segment.claudeStreamErrorResponseCount === 0 &&
      segment.inferenceParameterCompleteCount === 0
      ? null : 'model_observation_zero_inference_inexact';
  }
  if (segment.requestEnvelopeObservedCount !== inferenceCount) {
    return 'model_observation_request_envelope_count_inexact';
  }
  if (segment.requestedModelObservedCount !== inferenceCount) {
    return 'model_observation_requested_model_count_inexact';
  }
  if (segment.inferenceParameterCompleteCount !== inferenceCount) {
    return 'model_observation_parameter_count_inexact';
  }
  if (modelObservationProvider === 'claude_code') {
    return segment.responseModelObservedCount +
      segment.claudeStreamErrorResponseCount ===
      successfulProviderResponseCount(segment)
      ? null : 'model_observation_claude_response_count_inexact';
  }
  if (
    segment.modelRuntime.requested_model_id !==
    segment.modelRuntime.resolved_model_id
  ) return 'model_observation_codex_identity_inexact';
  if (segment.responseModelObservedCount > inferenceCount) {
    return 'model_observation_codex_response_count_inexact';
  }
  return null;
}

function modelRuntimeObservationIsExact(segment) {
  return modelRuntimeObservationInexactReason(segment) === null;
}

function successfulProviderResponseCount(segment) {
  let count = 0;
  for (const [status, statusCount] of segment.model.statuses.entries()) {
    if (status >= 200 && status < 300) count += statusCount;
  }
  return count;
}

function modelRuntimeObservation(segment) {
  const inferenceCount = segment.model.providerRequestCount;
  const observed = inferenceCount > 0;
  const resolvedObserved = modelObservationProvider === 'claude_code'
    ? segment.responseModelObservedCount > 0
    : observed;
  const catalogCounts =
    localCatalogFallbackCountsBeforeInferenceRequest(segment);
  return {
    schema_version: MODEL_OBSERVATION_SCHEMA,
    provider: modelObservationProvider,
    model_runtime: segment.modelRuntime,
    inference_request_count: inferenceCount,
    request_envelope_observed_count: segment.requestEnvelopeObservedCount,
    response_model_observed_count: segment.responseModelObservedCount,
    claude_stream_error_response_count:
      segment.claudeStreamErrorResponseCount,
    resolution_source: !resolvedObserved ? 'not_observed' :
      (modelObservationProvider === 'claude_code'
        ? 'response_envelope' : 'request_model_identity'),
    requested_model_observed_at_gateway: observed,
    resolved_model_observed_at_gateway: resolvedObserved,
    inference_parameter_capture_complete: observed,
    raw_request_bodies_persisted: false,
    local_catalog_fallback_request_count:
      segment.localCatalogFallbackRequestCount,
    local_catalog_fallback_request_counts_before_inference_request:
      catalogCounts === null ? [] : catalogCounts,
  };
}

function usageSealRejectionReason(segment) {
  if (!segment.cancellationComplete) return 'cancellation_incomplete';
  if (!segment.drainObserved) return 'stream_drain_unproven';
  if (!segment.quiescenceObserved) return 'quiescence_unproven';
  if (segment.model.activeRequestCount !== 0 ||
      segment.oauth.activeRequestCount !== 0) return 'active_requests_present';
  if (segment.sealed) return 'usage_segment_already_sealed';
  if (usageAttributionPoisoned) return 'usage_attribution_poisoned';
  if (unknownLateUsageEventCount !== 0) return 'unknown_late_usage';
  if (segment.modelObservationPoisoned) {
    return segment.modelObservationFailureReason || 'model_observation_poisoned';
  }
  const modelObservationInexactReason =
    modelRuntimeObservationInexactReason(segment);
  if (modelObservationInexactReason !== null) {
    return modelObservationInexactReason;
  }
  return null;
}

function sealAttemptUsage() {
  const segment = currentAttemptSegment;
  if (usageSealRejectionReason(segment) !== null) return null;
  attemptState = 'revoked';
  segment.sealed = true;
  return {
    schema_version: EVIDENCE_SCHEMA,
    policy_sha256: sha256Hex(canonicalJson(segment.policy)),
    model: surfaceEvidence(segment.model),
    oauth: surfaceEvidence(segment.oauth),
  };
}

function beginBootstrapRevoke() {
  const active = bootstrapSegment.oauth.activeRequestCount;
  bootstrapState = 'bootstrap_revoking';
  bootstrapSegment.oauthCancellationInitiatedRequestCount = active;
  initiateSegmentCancellation(bootstrapSegment);
  return active;
}

function cancelBootstrapInflight() {
  initiateSegmentCancellation(bootstrapSegment);
}

function completeBootstrapCancellation() {
  bootstrapSegment.oauthCancelledRequestCount =
    bootstrapSegment.oauthCancellationInitiatedRequestCount;
  bootstrapSegment.cancellationComplete = bootstrapSegment.oauth.activeRequestCount === 0;
  return bootstrapSegment.cancellationComplete;
}

function bootstrapDrainResponse() {
  if (!bootstrapSegment.cancellationComplete) return null;
  bootstrapSegment.drainObserved = bootstrapSegment.oauth.activeRequestCount === 0;
  return bootstrapSegment.drainObserved;
}

function bootstrapVerdict(ledger, kind, limit) {
  const denied = kind === 'request' ? ledger.requestLimitDeniedCount :
    kind === 'concurrency' ? ledger.concurrencyLimitDeniedCount : ledger.rateLimitDeniedCount;
  const observed = kind === 'request' ? ledger.providerRequestCount :
    kind === 'concurrency' ? ledger.maximumConcurrent : ledger.maximumRateWindowCount;
  return limitVerdict(denied, observed, limit);
}

function sendJson(response, payload) {
  const body = canonicalJson(payload);
  response.writeHead(200, {
    'content-type': 'application/json',
    'content-length': Buffer.byteLength(body),
    'connection': 'close',
  });
  response.end(body);
}

function rejectControl(response, status = 409) {
  response.writeHead(status, {'content-length': '0', 'connection': 'close'});
  response.end();
}

function responseHeader(command) {
  return {schema_version: SCHEMA, command};
}

function handleControl(payload, response) {
  if (payload === null || typeof payload !== 'object' || Array.isArray(payload) ||
      payload.schema_version !== SCHEMA || typeof payload.command !== 'string') {
    rejectControl(response, 400);
    return;
  }
  const command = payload.command;
  if (command === 'ready') {
    if (!exactKeys(payload, [
      'schema_version', 'command', 'coding_task_id', 'gateway_identity_id',
    ]) || payload.coding_task_id !== taskId ||
        payload.gateway_identity_id !== gatewayIdentityId) {
      rejectControl(response); return;
    }
    sendJson(response, {
      ...responseHeader(command), coding_task_id: taskId,
      gateway_identity_id: gatewayIdentityId,
      model_port: modelPort, oauth_port: oauthPort, control_port: controlPort,
      control_bind_host: controlBindHost,
      raw_request_or_response_bodies_persisted: false,
      raw_authorization_material_persisted: false,
    });
    return;
  }
  if (command === 'bootstrap_open') {
    if (!exactKeys(payload, [
      'schema_version', 'command', 'binding', 'oauth_bootstrap_policy',
      'oauth_bootstrap_policy_sha256',
    ]) || bootstrapState !== 'none' || bootstrapCompleted ||
        attemptState !== 'none' || finalizationEntered ||
        !validateBinding(payload.binding, true) ||
        !validateBootstrapPolicy(payload.oauth_bootstrap_policy) ||
        typeof payload.oauth_bootstrap_policy_sha256 !== 'string' ||
        sha256Hex(canonicalJson(payload.oauth_bootstrap_policy)) !==
          payload.oauth_bootstrap_policy_sha256) {
      rejectControl(response); return;
    }
    bootstrapBinding = payload.binding;
    bootstrapPolicy = payload.oauth_bootstrap_policy;
    bootstrapSegment = openBootstrapSegment(bootstrapPolicy);
    bootstrapState = 'bootstrap';
    sendJson(response, {
      ...responseHeader(command), binding: bootstrapBinding,
      oauth_bootstrap_policy_sha256: payload.oauth_bootstrap_policy_sha256,
      state: 'bootstrap', oauth_surface_available: true,
      model_surface_available: false,
      raw_authorization_material_persisted: false,
    });
    return;
  }
  if (command.startsWith('bootstrap_')) {
    if (!exactKeys(payload, ['schema_version', 'command', 'binding']) ||
        !sameValue(payload.binding, bootstrapBinding)) {
      rejectControl(response); return;
    }
    if (command === 'bootstrap_begin_revoke') {
      if (bootstrapState !== 'bootstrap') { rejectControl(response); return; }
      const active = beginBootstrapRevoke();
      sendJson(response, {
        ...responseHeader(command), binding: bootstrapBinding,
        state: 'bootstrap_revoking', oauth_new_requests_rejected: true,
        model_surface_available: false,
        oauth_active_request_count_at_revoke: active,
        oauth_cancellation_initiated_request_count: active,
      });
      return;
    }
    if (bootstrapState !== 'bootstrap_revoking') { rejectControl(response); return; }
    if (command === 'bootstrap_cancel_inflight') {
      cancelBootstrapInflight();
      awaitSegmentQuiescence(bootstrapSegment, response, () => {
        if (!completeBootstrapCancellation()) { rejectControl(response); return; }
        sendJson(response, {
          ...responseHeader(command), binding: bootstrapBinding,
          oauth_cancelled_request_count: bootstrapSegment.oauthCancelledRequestCount,
          cancellation_complete: true,
        });
      });
      return;
    }
    if (command === 'bootstrap_drain_streams') {
      if (bootstrapDrainResponse() !== true) { rejectControl(response); return; }
      sendJson(response, {
        ...responseHeader(command), binding: bootstrapBinding,
        oauth_streams_drained: true,
      });
      return;
    }
    if (command === 'bootstrap_observe_quiescence') {
      if (!bootstrapSegment.drainObserved) { rejectControl(response); return; }
      bootstrapSegment.quiescenceObserved = bootstrapSegment.oauth.activeRequestCount === 0;
      if (!bootstrapSegment.quiescenceObserved) { rejectControl(response); return; }
      sendJson(response, {
        ...responseHeader(command), binding: bootstrapBinding,
        oauth_active_request_count: 0,
      });
      return;
    }
    if (command === 'bootstrap_seal') {
      if (!bootstrapSegment.quiescenceObserved || bootstrapSegment.sealed) {
        rejectControl(response); return;
      }
      const ledger = bootstrapSegment.oauth;
      bootstrapSegment.sealed = true;
      bootstrapState = 'none';
      bootstrapCompleted = true;
      sendJson(response, {
        ...responseHeader(command), binding: bootstrapBinding,
        oauth_bootstrap_policy_sha256: sha256Hex(canonicalJson(bootstrapPolicy)),
        state_transitions: ['bootstrap', 'bootstrap_revoking', 'none'],
        oauth_received_request_count: ledger.receivedRequestCount,
        oauth_provider_request_count: ledger.providerRequestCount,
        oauth_denied_request_count: ledger.deniedRequestCount,
        oauth_request_limit_denied_count: ledger.requestLimitDeniedCount,
        oauth_concurrency_limit_denied_count: ledger.concurrencyLimitDeniedCount,
        oauth_rate_limit_denied_count: ledger.rateLimitDeniedCount,
        maximum_observed_concurrent_oauth_provider_requests: ledger.maximumConcurrent,
        maximum_observed_oauth_provider_requests_in_rate_window:
          ledger.maximumRateWindowCount,
        request_limit_verdict: bootstrapVerdict(
          ledger, 'request', bootstrapPolicy.max_provider_requests
        ),
        concurrency_limit_verdict: bootstrapVerdict(
          ledger, 'concurrency', bootstrapPolicy.max_concurrent_provider_requests
        ),
        rate_limit_verdict: bootstrapVerdict(
          ledger, 'rate', bootstrapPolicy.rate.max_provider_requests
        ),
        model_provider_request_count: 0,
        raw_headers_or_bodies_persisted: false,
        raw_authorization_material_persisted: false,
      });
      return;
    }
    rejectControl(response, 400);
    return;
  }
  if (command === 'activate') {
    if (!exactKeys(payload, [
      'schema_version', 'command', 'binding', 'model_runtime',
      'attempt_gateway_policy', 'attempt_gateway_policy_sha256',
      'agent_phase_timeout_seconds',
    ]) || !bootstrapCompleted || bootstrapState !== 'none' ||
        !['none', 'revoked'].includes(attemptState) || finalizationEntered ||
        usageAttributionPoisoned || unknownLateUsageEventCount !== 0 ||
        !validateBinding(payload.binding, false) ||
        !validateModelRuntime(payload.model_runtime) ||
        !validateAttemptPolicy(payload.attempt_gateway_policy) ||
        typeof payload.attempt_gateway_policy_sha256 !== 'string' ||
        sha256Hex(canonicalJson(payload.attempt_gateway_policy)) !==
          payload.attempt_gateway_policy_sha256 ||
        !safePositiveInteger(payload.agent_phase_timeout_seconds, 7200) ||
        !progressHistoryCapacityIsSufficient(
          payload.attempt_gateway_policy,
          payload.agent_phase_timeout_seconds
        )) {
      rejectControl(response); return;
    }
    attemptBinding = payload.binding;
    modelRuntime = payload.model_runtime;
    attemptPolicy = payload.attempt_gateway_policy;
    currentAttemptSegment = openAttemptSegment(attemptBinding, modelRuntime, attemptPolicy);
    attemptState = 'active';
    sendJson(response, {
      ...responseHeader(command), binding: attemptBinding, model_runtime: modelRuntime,
      attempt_gateway_policy_sha256: payload.attempt_gateway_policy_sha256,
      model_grant_state: 'active', oauth_grant_state: 'active',
      surfaces_activated_atomically: true, policy_activated_atomically: true,
      raw_request_or_response_bodies_persisted: false,
      raw_authorization_material_persisted: false,
    });
    return;
  }
  if (command === 'observe_progress') {
    if (!exactKeys(payload, [
      'schema_version', 'command', 'binding', 'after_sequence_number',
    ]) || !['active', 'revoking'].includes(attemptState) ||
        !sameValue(payload.binding, attemptBinding) ||
        !safeNonNegativeInteger(payload.after_sequence_number) ||
        currentAttemptSegment === null) {
      rejectControl(response); return;
    }
    const segment = currentAttemptSegment;
    const after = payload.after_sequence_number;
    const latest = segment.nextProgressSequenceNumber - 1;
    if (
      after < segment.progressAcknowledgedSequenceNumber ||
      after > segment.progressMaximumDeliveredSequenceNumber ||
      after > latest
    ) { rejectControl(response, 400); return; }
    if (after > segment.progressAcknowledgedSequenceNumber) {
      segment.progressEvents = segment.progressEvents.filter(
        event => event.sequence_number > after
      );
      segment.progressAcknowledgedSequenceNumber = after;
    }
    const events = segment.progressEvents
      .filter(event => event.sequence_number > after)
      .slice(0, MAX_PROGRESS_EVENTS_PER_PAGE);
    if (events.length > 0) {
      segment.progressMaximumDeliveredSequenceNumber = Math.max(
        segment.progressMaximumDeliveredSequenceNumber,
        events[events.length - 1].sequence_number
      );
    }
    sendJson(response, {
      ...responseHeader(command), binding: attemptBinding,
      after_sequence_number: after,
      latest_sequence_number: latest,
      history_complete: segment.progressHistoryComplete,
      events,
      model_active_request_count: segment.model.activeRequestCount,
      raw_request_or_response_bodies_persisted: false,
      raw_authorization_material_persisted: false,
    });
    return;
  }
  if (command === 'enter_finalization') {
    if (!exactKeys(payload, [
      'schema_version', 'command', 'coding_task_id', 'gateway_identity_id',
    ]) || attemptState !== 'revoked' || finalizationEntered ||
        usageAttributionPoisoned || unknownLateUsageEventCount !== 0 ||
        payload.coding_task_id !== taskId ||
        payload.gateway_identity_id !== gatewayIdentityId) {
      rejectControl(response); return;
    }
    finalizationEntered = true;
    sendJson(response, {
      ...responseHeader(command), coding_task_id: taskId,
      gateway_identity_id: gatewayIdentityId,
      attempt_grant_created: false, model_gateway_available: false,
      external_network_available: false, model_usage: emptyUsage(),
    });
    return;
  }
  const sealKeys = [
    'schema_version', 'command', 'binding', 'model_runtime',
    'attempt_gateway_policy_sha256',
  ];
  if (!(command === 'seal_usage' ? exactKeys(payload, sealKeys) :
        exactKeys(payload, ['schema_version', 'command', 'binding'])) ||
      !sameValue(payload.binding, attemptBinding)) {
    rejectControl(response, 400); return;
  }
  if (command === 'begin_revoke') {
    if (attemptState !== 'active') { rejectControl(response); return; }
    const snapshot = beginAttemptRevoke();
    sendJson(response, {
      ...responseHeader(command), binding: attemptBinding,
      model_grant_state: 'revoking', oauth_grant_state: 'revoking',
      model_new_requests_rejected: true, oauth_new_requests_rejected: true,
      surfaces_transitioned_atomically: true, ...snapshot,
    });
    return;
  }
  if (attemptState !== 'revoking') { rejectControl(response); return; }
  if (command === 'cancel_inflight') {
    cancelAttemptInflight();
    awaitSegmentQuiescence(currentAttemptSegment, response, () => {
      if (!completeAttemptCancellation()) { rejectControl(response); return; }
      sendJson(response, {
        ...responseHeader(command), binding: attemptBinding,
        model_cancelled_inflight_request_count:
          currentAttemptSegment.modelCancelledInflightRequestCount,
        oauth_cancelled_inflight_request_count:
          currentAttemptSegment.oauthCancelledInflightRequestCount,
        bulk_cancellation_complete: true,
      });
    });
    return;
  }
  if (command === 'drain_streams') {
    if (attemptDrainResponse() !== true) { rejectControl(response); return; }
    sendJson(response, {
      ...responseHeader(command), binding: attemptBinding,
      model_gateway_streams_drained: true, oauth_gateway_streams_drained: true,
    });
    return;
  }
  if (command === 'observe_quiescence') {
    if (!currentAttemptSegment.drainObserved) { rejectControl(response); return; }
    currentAttemptSegment.quiescenceObserved =
      currentAttemptSegment.model.activeRequestCount === 0 &&
      currentAttemptSegment.oauth.activeRequestCount === 0 &&
      recordsForSegment(currentAttemptSegment).length === 0;
    if (!currentAttemptSegment.quiescenceObserved) { rejectControl(response); return; }
    sendJson(response, {
      ...responseHeader(command), binding: attemptBinding,
      model_active_request_count: 0, oauth_active_request_count: 0,
    });
    return;
  }
  if (command === 'seal_usage') {
    if (!sameValue(payload.model_runtime, modelRuntime) ||
        payload.attempt_gateway_policy_sha256 !== sha256Hex(canonicalJson(attemptPolicy))) {
      rejectControl(response); return;
    }
    const segment = currentAttemptSegment;
    const rejectionReason = usageSealRejectionReason(segment);
    if (rejectionReason !== null) {
      sendJson(response, {
        ...responseHeader('seal_usage_rejected'), binding: attemptBinding,
        reason_code: rejectionReason,
        raw_request_or_response_bodies_persisted: false,
        raw_authorization_material_persisted: false,
      });
      return;
    }
    const policyEvidence = sealAttemptUsage();
    if (policyEvidence === null) { rejectControl(response); return; }
    sendJson(response, {
      ...responseHeader(command), binding: attemptBinding, model_runtime: modelRuntime,
      model_runtime_observation: modelRuntimeObservation(segment),
      attempt_gateway_policy_evidence: policyEvidence,
      model_usage: segment.modelUsage,
      model_provider_request_count: segment.model.providerRequestCount,
      oauth_provider_request_count: segment.oauth.providerRequestCount,
      model_denied_request_count: segment.model.deniedRequestCount,
      oauth_denied_request_count: segment.oauth.deniedRequestCount,
      model_cancelled_inflight_request_count:
        segment.modelCancelledInflightRequestCount,
      oauth_cancelled_inflight_request_count:
        segment.oauthCancelledInflightRequestCount,
      late_model_usage_event_count: segment.lateModelUsageEventCount,
      unknown_late_usage_event_count: 0,
      model_active_request_count_at_seal: segment.model.activeRequestCount,
      oauth_active_request_count_at_seal: segment.oauth.activeRequestCount,
      model_streams_drained: true, oauth_streams_drained: true,
      model_usage_segment_sealed: true, oauth_usage_segment_sealed: true,
      model_grant_state: 'revoked', oauth_grant_state: 'revoked',
      model_grant_state_transitions: ['active', 'revoking', 'revoked'],
      oauth_grant_state_transitions: ['active', 'revoking', 'revoked'],
      model_usage_event_count: segment.modelUsageEventCount,
      raw_request_or_response_bodies_persisted: false,
      raw_authorization_material_persisted: false,
    });
    return;
  }
  rejectControl(response, 400);
}

const controlServer = http.createServer((request, response) => {
  if (request.method !== 'POST' || request.url !== '/' ||
      !['127.0.0.1', '::ffff:127.0.0.1'].includes(request.socket.remoteAddress)) {
    rejectControl(response, 403);
    return;
  }
  let observed = 0;
  const chunks = [];
  request.on('data', chunk => {
    observed += chunk.length;
    if (observed > MAX_CONTROL_BYTES) request.destroy();
    else chunks.push(chunk);
  });
  request.on('end', () => {
    let raw;
    let payload;
    try {
      raw = utf8.decode(Buffer.concat(chunks));
      payload = JSON.parse(raw);
      if (raw !== canonicalJson(payload)) throw new Error('non-canonical control JSON');
    } catch (_error) {
      rejectControl(response, 400);
      return;
    }
    handleControl(payload, response);
  });
});

modelServer.listen(modelPort, '0.0.0.0');
oauthServer.listen(oauthPort, '0.0.0.0');
controlServer.listen(controlPort, controlBindHost);
"""

PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256 = (
    "52aaf39d317a488141dc4e9d5914f63af4ed54751b57c786fe905da1475eef17"
)
if hashlib.sha256(PRODUCTION_GATEWAY_SIDECAR_SOURCE.encode("utf-8")).hexdigest() != (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
):
    raise RuntimeError("production gateway sidecar source digest is stale")
_DEFAULT_NODE_EXECUTABLE = PurePosixPath("/usr/local/bin/node")


def build_production_gateway_sidecar_program(
    *,
    node_executable: PurePosixPath = _DEFAULT_NODE_EXECUTABLE,
) -> GatewaySidecarProgram:
    """Build the exact program admitted by ``ProductionDeclaredGatewayRuntime``."""

    return GatewaySidecarProgram(
        node_executable=node_executable,
        server_source=PRODUCTION_GATEWAY_SIDECAR_SOURCE,
        server_source_sha256=PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
    )
