"""Build the fixed container-local Codex device-authorization relay.

The existing credential scanner remains authoritative over raw provider bytes.
A positive scan is reported only as ``provider_sensitive_output_contained`` after
the strict parser has discarded those bytes; an incomplete scan still fails closed.
No raw stream or credential-derived value is returned to the host process.
"""

from __future__ import annotations

import json
import math
import re

from tools.feasibility_checks._support.container_credential_store import (
    ContainerCredentialStoreCommand,
)

_MAXIMUM_PROVIDER_OUTPUT_BYTES = 64 * 1024
_APP_SERVER_CLOSE_TIMEOUT_MILLISECONDS = 2_000
_SCANNER_TIMEOUT_MILLISECONDS = 2_000
_CANONICAL_ABSOLUTE_TIMEOUT_NANOSECONDS = re.compile(r"[1-9][0-9]{0,23}")
_MINIMUM_PROVIDER_COMPLETION_RESERVE_NANOSECONDS = 10_000_000_000

_PROVIDER_PROCESS_FILTER_PROGRAM = r"""
import ctypes
import errno
import os
import sys


class ScmpArgCmp(ctypes.Structure):
    _fields_ = (
        ("arg", ctypes.c_uint),
        ("op", ctypes.c_uint),
        ("datum_a", ctypes.c_uint64),
        ("datum_b", ctypes.c_uint64),
    )


library = ctypes.CDLL("libseccomp.so.2")
library.seccomp_init.argtypes = (ctypes.c_uint32,)
library.seccomp_init.restype = ctypes.c_void_p
library.seccomp_release.argtypes = (ctypes.c_void_p,)
library.seccomp_rule_add.argtypes = (
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.c_int,
    ctypes.c_uint,
)
library.seccomp_rule_add.restype = ctypes.c_int
library.seccomp_rule_add_array.argtypes = (
    ctypes.c_void_p,
    ctypes.c_uint32,
    ctypes.c_int,
    ctypes.c_uint,
    ctypes.POINTER(ScmpArgCmp),
)
library.seccomp_rule_add_array.restype = ctypes.c_int
library.seccomp_load.argtypes = (ctypes.c_void_p,)
library.seccomp_load.restype = ctypes.c_int
library.seccomp_syscall_resolve_name.argtypes = (ctypes.c_char_p,)
library.seccomp_syscall_resolve_name.restype = ctypes.c_int

SCMP_ACT_ALLOW = 0x7FFF0000
SCMP_ACT_ERRNO = 0x00050000 | errno.EPERM
SCMP_ACT_ENOSYS = 0x00050000 | errno.ENOSYS
SCMP_CMP_MASKED_EQ = 7
CLONE_THREAD = 0x00010000

context = library.seccomp_init(SCMP_ACT_ALLOW)
if not context:
    raise SystemExit(126)
try:
    for name in (b"fork", b"vfork", b"unshare", b"setns"):
        number = library.seccomp_syscall_resolve_name(name)
        if number >= 0 and library.seccomp_rule_add(context, SCMP_ACT_ERRNO, number, 0) != 0:
            raise SystemExit(126)
    clone3_number = library.seccomp_syscall_resolve_name(b"clone3")
    if clone3_number >= 0 and library.seccomp_rule_add(
        context,
        SCMP_ACT_ENOSYS,
        clone3_number,
        0,
    ) != 0:
        raise SystemExit(126)
    clone_number = library.seccomp_syscall_resolve_name(b"clone")
    if clone_number >= 0:
        comparison = ScmpArgCmp(0, SCMP_CMP_MASKED_EQ, CLONE_THREAD, 0)
        if library.seccomp_rule_add_array(
            context,
            SCMP_ACT_ERRNO,
            clone_number,
            1,
            ctypes.byref(comparison),
        ) != 0:
            raise SystemExit(126)
    if library.seccomp_load(context) != 0:
        raise SystemExit(126)
finally:
    library.seccomp_release(context)

if len(sys.argv) < 2:
    raise SystemExit(126)
os.execvp(sys.argv[1], sys.argv[1:])
""".strip()


def build_container_local_codex_device_authorization_relay_arguments(
    *,
    expected_user_agent: str,
    expected_codex_home: str,
    provider_arguments: tuple[str, ...],
    scanner_command: ContainerCredentialStoreCommand,
    provider_uid: int,
    provider_gid: int,
    timeout_seconds: float | None,
    absolute_provider_deadline_monotonic_nanoseconds: str | None = None,
    absolute_completion_deadline_monotonic_nanoseconds: str | None = None,
    client_name: str = "agent-memory-lab-feasibility",
    client_title: str = "Agent Memory Lab Feasibility",
    relay_login_id: bool = False,
) -> tuple[str, ...]:
    """Return one fixed Node command that never forwards provider streams."""

    if not isinstance(expected_user_agent, str) or not expected_user_agent:
        raise ValueError("expected_user_agent must be a non-empty string")
    if not isinstance(expected_codex_home, str) or not expected_codex_home.startswith("/"):
        raise ValueError("expected_codex_home must be an absolute path")
    for label, value in (("client_name", client_name), ("client_title", client_title)):
        if (
            type(value) is not str
            or not 1 <= len(value) <= 128
            or any(ord(character) < 0x20 or ord(character) > 0x7E for character in value)
        ):
            raise ValueError(f"{label} must be bounded printable ASCII")
    if type(relay_login_id) is not bool:
        raise TypeError("relay_login_id must be a bool")
    if not provider_arguments or any(
        not isinstance(argument, str) or not argument or "\x00" in argument
        for argument in provider_arguments
    ):
        raise ValueError("provider_arguments must contain non-empty strings")
    if type(scanner_command) is not ContainerCredentialStoreCommand:
        raise TypeError("scanner_command must be a ContainerCredentialStoreCommand")
    if not scanner_command.reads_stdin:
        raise ValueError("scanner_command must inspect standard input")
    if any(type(value) is not int or value < 0 for value in (provider_uid, provider_gid)):
        raise ValueError("provider uid and gid must be non-negative integers")
    if provider_uid != scanner_command.run_as_uid and scanner_command.run_as_uid != 0:
        raise ValueError("a separated provider identity requires a root scanner supervisor")
    absolute_deadlines_supplied = (
        absolute_provider_deadline_monotonic_nanoseconds is not None
        and absolute_completion_deadline_monotonic_nanoseconds is not None
    )
    if (
        timeout_seconds is None
        and not absolute_deadlines_supplied
        or timeout_seconds is not None
        and (
            absolute_provider_deadline_monotonic_nanoseconds is not None
            or absolute_completion_deadline_monotonic_nanoseconds is not None
        )
    ):
        raise ValueError(
            "exactly one relative timeout or absolute container deadline pair is required"
        )
    if timeout_seconds is not None and (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be positive and finite")
    for value in (
        absolute_provider_deadline_monotonic_nanoseconds,
        absolute_completion_deadline_monotonic_nanoseconds,
    ):
        if value is not None and (
            type(value) is not str
            or _CANONICAL_ABSOLUTE_TIMEOUT_NANOSECONDS.fullmatch(value) is None
        ):
            raise ValueError("absolute container deadlines must be canonical decimal")
    if absolute_deadlines_supplied and (
        int(absolute_completion_deadline_monotonic_nanoseconds)
        - int(absolute_provider_deadline_monotonic_nanoseconds)
        < _MINIMUM_PROVIDER_COMPLETION_RESERVE_NANOSECONDS
    ):
        raise ValueError("absolute container deadlines must preserve ten seconds")
    timeout_milliseconds = (
        None if timeout_seconds is None else max(1, math.floor(timeout_seconds * 1_000))
    )
    configuration = json.dumps(
        {
            "absoluteCompletionDeadlineMonotonicNanoseconds": (
                absolute_completion_deadline_monotonic_nanoseconds
            ),
            "absoluteProviderDeadlineMonotonicNanoseconds": (
                absolute_provider_deadline_monotonic_nanoseconds
            ),
            "closeTimeoutMilliseconds": _APP_SERVER_CLOSE_TIMEOUT_MILLISECONDS,
            "clientName": client_name,
            "clientTitle": client_title,
            "expectedCodexHome": expected_codex_home,
            "expectedUserAgent": expected_user_agent,
            "maximumProviderOutputBytes": _MAXIMUM_PROVIDER_OUTPUT_BYTES,
            "providerArguments": provider_arguments,
            "providerProcessFilterProgram": _PROVIDER_PROCESS_FILTER_PROGRAM,
            "providerGid": provider_gid,
            "providerUid": provider_uid,
            "relayLoginId": relay_login_id,
            "scannerArguments": scanner_command.arguments,
            "scannerRunAsUid": scanner_command.run_as_uid,
            "scannerTimeoutMilliseconds": _SCANNER_TIMEOUT_MILLISECONDS,
            "timeoutMilliseconds": timeout_milliseconds,
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    script = _NODE_RELAY_TEMPLATE.replace("__AML_CONFIGURATION__", configuration)
    return ("node", "-e", script)


_NODE_RELAY_TEMPLATE = r"""
'use strict';
const childProcess = require('child_process');
const fs = require('fs');
const configuration = __AML_CONFIGURATION__;
const DEVICE_URL = 'https://auth.openai.com/codex/device';
const LOGIN_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const USER_CODE = /^[A-Z0-9]{4}-[A-Z0-9]{5}$/;
const FAILURE_KINDS = new Set([
  'process_start_failed', 'timeout', 'process_failed', 'output_limit_exceeded',
  'output_invalid', 'sensitive_output', 'prompt_delivery_failed', 'process_drain_failed',
]);

function strictJson(line) {
  let index = 0;
  function whitespace() {
    while (index < line.length && /[\u0020\u0009\u000a\u000d]/.test(line[index])) index += 1;
  }
  function stringValue() {
    if (line[index] !== '"') throw new Error();
    const start = index;
    index += 1;
    while (index < line.length) {
      const code = line.charCodeAt(index);
      if (code < 0x20) throw new Error();
      if (line[index] === '\\') {
        index += 2;
        continue;
      }
      if (line[index] === '"') {
        index += 1;
        return JSON.parse(line.slice(start, index));
      }
      index += 1;
    }
    throw new Error();
  }
  function numberValue() {
    const match = /^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/.exec(line.slice(index));
    if (match === null) throw new Error();
    index += match[0].length;
    const value = Number(match[0]);
    if (!Number.isFinite(value)) throw new Error();
    return {amlNumberLexeme: match[0], amlNumberValue: value};
  }
  function value() {
    whitespace();
    if (line[index] === '{') return objectValue();
    if (line[index] === '[') return arrayValue();
    if (line[index] === '"') return stringValue();
    for (const [literal, result] of [['true', true], ['false', false], ['null', null]]) {
      if (line.startsWith(literal, index)) {
        index += literal.length;
        return result;
      }
    }
    return numberValue();
  }
  function objectValue() {
    index += 1;
    whitespace();
    const result = Object.create(null);
    const keys = new Set();
    if (line[index] === '}') { index += 1; return result; }
    while (true) {
      whitespace();
      const key = stringValue();
      if (keys.has(key)) throw new Error();
      keys.add(key);
      whitespace();
      if (line[index] !== ':') throw new Error();
      index += 1;
      result[key] = value();
      whitespace();
      if (line[index] === '}') { index += 1; return result; }
      if (line[index] !== ',') throw new Error();
      index += 1;
    }
  }
  function arrayValue() {
    index += 1;
    whitespace();
    const result = [];
    if (line[index] === ']') { index += 1; return result; }
    while (true) {
      result.push(value());
      whitespace();
      if (line[index] === ']') { index += 1; return result; }
      if (line[index] !== ',') throw new Error();
      index += 1;
    }
  }
  const parsed = value();
  whitespace();
  if (index !== line.length) throw new Error();
  return parsed;
}

function exactKeys(value, expected) {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  return actual.length === wanted.length && actual.every((key, index) => key === wanted[index]);
}
function exactInteger(value, expected) {
  return value !== null && typeof value === 'object' &&
    value.amlNumberLexeme === String(expected) && value.amlNumberValue === expected;
}
function emit(value) {
  process.stdout.write(JSON.stringify(value) + '\n');
}
let terminalWritten = false;
let activeProvider = null;
let activeScanner = null;
function terminalFailure(kind) {
  if (terminalWritten) return;
  terminalWritten = true;
  emit({event: 'terminal', failure_kind: FAILURE_KINDS.has(kind) ? kind : 'output_invalid',
    schema_version: 1, status: 'failed'});
}
function terminalSuccess(providerSensitiveOutputContained) {
  if (terminalWritten) return;
  terminalWritten = true;
  emit({event: 'terminal', inspection_completed: true,
    provider_sensitive_output_contained: providerSensitiveOutputContained,
    schema_version: 1, secret_exposure_detected: false, status: 'succeeded'});
}

async function main() {
  if (typeof process.getuid !== 'function' || process.getuid() !== configuration.scannerRunAsUid) {
    terminalFailure('process_start_failed');
    return;
  }
  function liveProviderProcesses() {
    const live = new Set();
    for (const entry of fs.readdirSync('/proc')) {
      if (!/^[0-9]+$/.test(entry)) continue;
      try {
        const status = fs.readFileSync(`/proc/${entry}/status`, 'utf8');
        const uid = /^Uid:\\s+([0-9]+)\\s+([0-9]+)/m.exec(status);
        const state = /^State:\\s+([^\\s])/m.exec(status);
        if (uid !== null && Number(uid[1]) === configuration.providerUid &&
            Number(uid[2]) === configuration.providerUid && state !== null && state[1] !== 'Z') {
          live.add(Number(entry));
        }
      } catch (_error) {}
    }
    return live;
  }
  const identitiesAreSeparated = configuration.providerUid !== configuration.scannerRunAsUid;
  let baselineProviderProcesses;
  try {
    baselineProviderProcesses = identitiesAreSeparated ? liveProviderProcesses() : new Set();
  } catch (_error) {
    terminalFailure('process_start_failed');
    return;
  }
  let providerDeadlineNanoseconds = null;
  let completionDeadlineNanoseconds = null;
  const providerDeadlineText =
    configuration.absoluteProviderDeadlineMonotonicNanoseconds;
  const completionDeadlineText =
    configuration.absoluteCompletionDeadlineMonotonicNanoseconds;
  if ((providerDeadlineText === null) !== (completionDeadlineText === null)) {
    terminalFailure('process_start_failed');
    return;
  }
  if (providerDeadlineText !== null) {
    if (typeof providerDeadlineText !== 'string' ||
        typeof completionDeadlineText !== 'string' ||
        !/^[1-9][0-9]{0,23}$/.test(providerDeadlineText) ||
        !/^[1-9][0-9]{0,23}$/.test(completionDeadlineText)) {
      terminalFailure('process_start_failed');
      return;
    }
    try {
      providerDeadlineNanoseconds = BigInt(providerDeadlineText);
      completionDeadlineNanoseconds = BigInt(completionDeadlineText);
    } catch (_error) {
      terminalFailure('process_start_failed');
      return;
    }
    if (completionDeadlineNanoseconds - providerDeadlineNanoseconds < 10000000000n) {
      terminalFailure('process_start_failed');
      return;
    }
  }
  function remainingMilliseconds(deadlineNanoseconds) {
    const remainingNanoseconds = deadlineNanoseconds - process.hrtime.bigint();
    if (remainingNanoseconds <= 0n) return null;
    const value = remainingNanoseconds / 1000000n;
    return value < 1n ? null : value;
  }
  function completionPhaseTimeoutMilliseconds(fixedCeilingMilliseconds) {
    if (completionDeadlineNanoseconds === null) return fixedCeilingMilliseconds;
    const remaining = remainingMilliseconds(completionDeadlineNanoseconds);
    if (remaining === null) return null;
    return Number(remaining < BigInt(fixedCeilingMilliseconds) ?
      remaining : BigInt(fixedCeilingMilliseconds));
  }
  function completionExpiredBeforeTerminalSuccess() {
    return completionDeadlineNanoseconds !== null &&
      remainingMilliseconds(completionDeadlineNanoseconds) === null;
  }
  function deadlineExpiredAt(deadlineNanoseconds, sampledNowNanoseconds) {
    return deadlineNanoseconds !== null &&
      deadlineNanoseconds - sampledNowNanoseconds < 1000000n;
  }
  function providerDeadlineExpiredNow() {
    return deadlineExpiredAt(
      providerDeadlineNanoseconds,
      process.hrtime.bigint(),
    );
  }
  function phaseOrCompletionExpiredNow(phaseDeadlineNanoseconds) {
    const sampledNowNanoseconds = process.hrtime.bigint();
    return deadlineExpiredAt(phaseDeadlineNanoseconds, sampledNowNanoseconds) ||
      deadlineExpiredAt(completionDeadlineNanoseconds, sampledNowNanoseconds);
  }
  let provider;
  try {
    const providerOptions = {detached: true, env: process.env,
      stdio: ['pipe', 'pipe', 'pipe']};
    if (typeof process.getuid !== 'function' || typeof process.getgid !== 'function') {
      terminalFailure('process_start_failed');
      return;
    }
    let providerProgram = configuration.providerArguments[0];
    let providerArguments = configuration.providerArguments.slice(1);
    if (identitiesAreSeparated) {
      providerProgram = '/usr/bin/setpriv';
      providerArguments = [
        '--reuid=' + String(configuration.providerUid),
        '--regid=' + String(configuration.providerGid),
        '--clear-groups',
        '--bounding-set=-all',
        '--no-new-privs',
        '/usr/bin/python3',
        '-c',
        configuration.providerProcessFilterProgram,
        ...configuration.providerArguments,
      ];
    } else if (process.getuid() !== configuration.providerUid ||
               process.getgid() !== configuration.providerGid) {
      providerOptions.uid = configuration.providerUid;
      providerOptions.gid = configuration.providerGid;
    }
    if (providerDeadlineNanoseconds !== null) {
      const remaining = remainingMilliseconds(providerDeadlineNanoseconds);
      if (remaining === null || remaining > 2147483647n) {
        terminalFailure('timeout');
        return;
      }
    }
    provider = childProcess.spawn(
      providerProgram,
      providerArguments,
      providerOptions,
    );
    activeProvider = provider;
  } catch (_error) {
    terminalFailure('process_start_failed');
    return;
  }

  const stdoutChunks = [];
  const stderrChunks = [];
  let stdoutBytes = 0;
  let stderrBytes = 0;
  let pending = Buffer.alloc(0);
  let initializeAcknowledged = false;
  let loginRequestSent = false;
  let loginId = null;
  let promptEmitted = false;
  let completed = false;
  let failureKind = null;
  let providerClosed = false;
  let providerStarted = false;
  let closeTimer = null;
  let closePhaseDeadlineNanoseconds = null;
  let finalized = false;

  function killProviderGroup() {
    if (provider.pid === undefined || providerClosed) return;
    try { process.kill(-provider.pid, 'SIGKILL'); } catch (_error) {}
  }
  function closeInput() {
    try { provider.stdin.end(); } catch (_error) {}
  }
  function fail(kind) {
    if (failureKind === null) failureKind = kind;
    closeInput();
    killProviderGroup();
  }
  function append(chunks, chunk, stream) {
    const next = (stream === 'stdout' ? stdoutBytes : stderrBytes) + chunk.length;
    if (next > configuration.maximumProviderOutputBytes) {
      fail('output_limit_exceeded');
      return false;
    }
    chunks.push(Buffer.from(chunk));
    if (stream === 'stdout') stdoutBytes = next;
    else stderrBytes = next;
    return true;
  }
  function sendLoginRequest() {
    if (!initializeAcknowledged || loginRequestSent || pending.length !== 0) {
      fail('output_invalid');
      return;
    }
    const messages = [
      {method: 'initialized', params: {}},
      {id: 2, method: 'account/login/start', params: {type: 'chatgptDeviceCode'}},
    ];
    const serializedMessages =
      messages.map(value => JSON.stringify(value) + '\n').join('');
    const providerExpiredBeforeLoginRequestWrite = providerDeadlineExpiredNow();
    if (providerExpiredBeforeLoginRequestWrite) {
      fail('timeout');
      return;
    }
    loginRequestSent = true;
    try {
      provider.stdin.write(serializedMessages);
    } catch (_error) { fail('process_drain_failed'); }
  }
  function acceptLine(line) {
    const providerExpiredAtAcceptLineEntry = providerDeadlineExpiredNow();
    if (providerExpiredAtAcceptLineEntry) {
      fail('timeout');
      return;
    }
    let message;
    try { message = strictJson(line.toString('utf8')); } catch (_error) {
      fail('output_invalid'); return;
    }
    if (completed) { fail('output_invalid'); return; }
    if (exactInteger(message.id, 1) && exactKeys(message, ['id', 'result'])) {
      const result = message.result;
      if (initializeAcknowledged || !exactKeys(
        result, ['userAgent', 'codexHome', 'platformFamily', 'platformOs'],
      ) || result.userAgent !== configuration.expectedUserAgent ||
          result.codexHome !== configuration.expectedCodexHome ||
          result.platformFamily !== 'unix' || result.platformOs !== 'linux') {
        fail('output_invalid'); return;
      }
      initializeAcknowledged = true;
      return;
    }
    if (exactInteger(message.id, 2) && exactKeys(message, ['id', 'result'])) {
      const result = message.result;
      if (!loginRequestSent || promptEmitted || !exactKeys(
        result, ['type', 'loginId', 'verificationUrl', 'userCode'],
      ) || result.type !== 'chatgptDeviceCode' || typeof result.loginId !== 'string' ||
          !LOGIN_ID.test(result.loginId) || result.verificationUrl !== DEVICE_URL ||
          typeof result.userCode !== 'string' || !USER_CODE.test(result.userCode)) {
        fail('output_invalid'); return;
      }
      const prompt = {event: 'device_prompt', schema_version: 1,
        verification_url: DEVICE_URL, user_code: result.userCode};
      if (configuration.relayLoginId) prompt.login_id = result.loginId;
      const providerExpiredBeforePromptEmit = providerDeadlineExpiredNow();
      if (providerExpiredBeforePromptEmit) {
        fail('timeout');
        return;
      }
      loginId = result.loginId;
      promptEmitted = true;
      emit(prompt);
      return;
    }
    if (message.method === 'account/login/completed' && exactKeys(message, ['method', 'params'])) {
      const params = message.params;
      if (loginId === null || !exactKeys(params, ['loginId', 'success', 'error']) ||
          params.loginId !== loginId) { fail('output_invalid'); return; }
      if (params.success === true && params.error === null) {
        const closeTimeoutMilliseconds = completionPhaseTimeoutMilliseconds(
          configuration.closeTimeoutMilliseconds,
        );
        if (closeTimeoutMilliseconds === null) {
          fail('process_drain_failed');
          return;
        }
        closePhaseDeadlineNanoseconds =
          process.hrtime.bigint() +
          BigInt(closeTimeoutMilliseconds) * 1000000n;
        const providerExpiredBeforeCompletionState = providerDeadlineExpiredNow();
        if (providerExpiredBeforeCompletionState) {
          fail('timeout');
          return;
        }
        completed = true;
        closeInput();
        const closePhaseRemainingMilliseconds =
          remainingMilliseconds(closePhaseDeadlineNanoseconds);
        if (closePhaseRemainingMilliseconds === null) {
          fail('process_drain_failed');
          return;
        }
        closeTimer = setTimeout(
          () => fail('process_drain_failed'),
          Number(closePhaseRemainingMilliseconds),
        );
        return;
      }
      if (params.success === false) { fail('process_failed'); return; }
    }
    fail('output_invalid');
  }
  function consumeStdout(chunk) {
    if (!append(stdoutChunks, chunk, 'stdout')) return;
    pending = Buffer.concat([pending, chunk]);
    while (failureKind === null) {
      const newline = pending.indexOf(0x0a);
      if (newline < 0) break;
      const line = pending.subarray(0, newline);
      pending = pending.subarray(newline + 1);
      if (line.toString('utf8').trim() !== '') acceptLine(line);
      if (initializeAcknowledged && !loginRequestSent && pending.length === 0) sendLoginRequest();
    }
  }

  const providerClosedPromise = new Promise(resolve => {
    provider.once('spawn', () => {
      providerStarted = true;
      const initialize = {id: 1, method: 'initialize', params: {capabilities: {
        optOutNotificationMethods: ['account/updated', 'configWarning',
          'remoteControl/status/changed']}, clientInfo: {name: configuration.clientName,
          title: configuration.clientTitle, version: 'v8.1'}}};
      const serializedInitialize = JSON.stringify(initialize) + '\n';
      const providerExpiredBeforeInitializeWrite =
        providerDeadlineNanoseconds !== null &&
        remainingMilliseconds(providerDeadlineNanoseconds) === null;
      if (providerExpiredBeforeInitializeWrite) {
        fail('timeout');
        return;
      }
      try { provider.stdin.write(serializedInitialize); }
      catch (_error) { fail('process_drain_failed'); }
    });
    provider.once('error', () => { fail('process_start_failed'); });
    provider.stdout.on('data', consumeStdout);
    provider.stderr.on('data', chunk => { append(stderrChunks, chunk, 'stderr'); });
    provider.once('close', (code, signal) => {
      providerClosed = true;
      activeProvider = null;
      function recordCloseDeadlineFailure() {
        const sampledNowNanoseconds = process.hrtime.bigint();
        if (failureKind === null && deadlineExpiredAt(
          providerDeadlineNanoseconds,
          sampledNowNanoseconds,
        )) {
          failureKind = 'timeout';
        } else if (failureKind === null && deadlineExpiredAt(
          closePhaseDeadlineNanoseconds,
          sampledNowNanoseconds,
        )) {
          failureKind = 'process_drain_failed';
        }
      }
      recordCloseDeadlineFailure();
      if (closeTimer !== null) clearTimeout(closeTimer);
      if (pending.toString('utf8').trim() !== '') failureKind = 'output_invalid';
      pending = Buffer.alloc(0);
      if (failureKind === null && (!providerStarted || code !== 0 || signal !== null)) {
        failureKind = 'process_failed';
      }
      if (failureKind === null && (!initializeAcknowledged || !loginRequestSent ||
          !promptEmitted || !completed)) failureKind = 'output_invalid';
      recordCloseDeadlineFailure();
      resolve();
    });
  });
  let timeoutMilliseconds = configuration.timeoutMilliseconds;
  if (providerDeadlineNanoseconds !== null) {
    const remaining = remainingMilliseconds(providerDeadlineNanoseconds);
    if (remaining === null || remaining > 2147483647n) {
      fail('timeout');
      timeoutMilliseconds = null;
    } else {
      timeoutMilliseconds = Number(remaining);
    }
  }
  const deadline = timeoutMilliseconds === null ? null :
    setTimeout(() => fail('timeout'), timeoutMilliseconds);
  for (const name of ['SIGTERM', 'SIGINT', 'SIGHUP']) {
    process.once(name, () => fail('process_drain_failed'));
  }
  await providerClosedPromise;
  const sampledAfterCloseNanoseconds = process.hrtime.bigint();
  const providerExpiredAfterClose = deadlineExpiredAt(
    providerDeadlineNanoseconds,
    sampledAfterCloseNanoseconds,
  );
  if (providerExpiredAfterClose && failureKind === null) failureKind = 'timeout';
  const closePhaseExpiredAfterClose = deadlineExpiredAt(
    closePhaseDeadlineNanoseconds,
    sampledAfterCloseNanoseconds,
  );
  if (closePhaseExpiredAfterClose && failureKind === null) {
    failureKind = 'process_drain_failed';
  }
  if (deadline !== null) clearTimeout(deadline);

  async function drainProviderDescendants() {
    if (!identitiesAreSeparated) return true;
    const phaseTimeoutMilliseconds = completionPhaseTimeoutMilliseconds(
      configuration.closeTimeoutMilliseconds,
    );
    if (phaseTimeoutMilliseconds === null) return false;
    const fixedDrainDeadlineNanoseconds =
      process.hrtime.bigint() + BigInt(phaseTimeoutMilliseconds) * 1000000n;
    while (true) {
      let descendants;
      try {
        descendants = [...liveProviderProcesses()].filter(
          pid => !baselineProviderProcesses.has(pid),
        );
      } catch (_error) { return false; }
      if (descendants.length === 0) {
        if (phaseOrCompletionExpiredNow(fixedDrainDeadlineNanoseconds)) {
          return false;
        }
        return true;
      }
      for (const pid of descendants) {
        try { process.kill(pid, 'SIGKILL'); } catch (_error) {}
      }
      let remaining = remainingMilliseconds(fixedDrainDeadlineNanoseconds);
      if (remaining === null) return false;
      if (completionDeadlineNanoseconds !== null) {
        const completionRemaining = remainingMilliseconds(completionDeadlineNanoseconds);
        if (completionRemaining === null) return false;
        if (completionRemaining < remaining) remaining = completionRemaining;
      }
      await new Promise(resolve => setTimeout(
        resolve,
        Number(remaining < 10n ? remaining : 10n),
      ));
    }
  }
  if (!await drainProviderDescendants()) {
    terminalFailure('process_drain_failed');
    return;
  }

  async function scanOutput() {
    const preSpawnScannerTimeoutMilliseconds = completionPhaseTimeoutMilliseconds(
      configuration.scannerTimeoutMilliseconds,
    );
    if (preSpawnScannerTimeoutMilliseconds === null) {
      return {completed: false, sensitiveDetected: true};
    }
    const scannerPhaseDeadlineNanoseconds =
      process.hrtime.bigint() +
      BigInt(preSpawnScannerTimeoutMilliseconds) * 1000000n;
    let scanner;
    try {
      scanner = childProcess.spawn(configuration.scannerArguments[0],
        configuration.scannerArguments.slice(1),
        {detached: true, stdio: ['pipe', 'pipe', 'pipe']});
      activeScanner = scanner;
    } catch (_error) { return {completed: false, sensitiveDetected: true}; }
    const scannerOut = [];
    const scannerErr = [];
    let scannerOutBytes = 0;
    let scannerErrBytes = 0;
    scanner.stdout.on('data', chunk => {
      scannerOutBytes += chunk.length;
      if (scannerOutBytes <= 4096) scannerOut.push(Buffer.from(chunk));
    });
    scanner.stderr.on('data', chunk => {
      scannerErrBytes += chunk.length;
      if (scannerErrBytes <= 4096) scannerErr.push(Buffer.from(chunk));
    });
    let scannerTimedOut = false;
    const closed = new Promise(resolve => scanner.once('close', code => {
      activeScanner = null;
      resolve(code);
    }));
    scanner.once('error', () => {});
    let postSpawnScannerTimeoutMilliseconds =
      remainingMilliseconds(scannerPhaseDeadlineNanoseconds);
    if (postSpawnScannerTimeoutMilliseconds !== null &&
        completionDeadlineNanoseconds !== null) {
      const completionRemaining =
        remainingMilliseconds(completionDeadlineNanoseconds);
      if (completionRemaining === null) {
        postSpawnScannerTimeoutMilliseconds = null;
      } else if (completionRemaining < postSpawnScannerTimeoutMilliseconds) {
        postSpawnScannerTimeoutMilliseconds = completionRemaining;
      }
    }
    let scannerDeadline = null;
    function killScanner() {
      scannerTimedOut = true;
      try {
        if (scanner.pid === undefined) scanner.kill('SIGKILL');
        else process.kill(-scanner.pid, 'SIGKILL');
      } catch (_error) {
        try { scanner.kill('SIGKILL'); } catch (_ignored) {}
      }
    }
    if (postSpawnScannerTimeoutMilliseconds === null) {
      killScanner();
    } else {
      scannerDeadline = setTimeout(
        killScanner,
        Number(postSpawnScannerTimeoutMilliseconds),
      );
      try {
        scanner.stdin.end(Buffer.concat([
          Buffer.concat(stdoutChunks, stdoutBytes), Buffer.from([0]),
          Buffer.concat(stderrChunks, stderrBytes),
        ]));
      } catch (_error) { killScanner(); }
    }
    const scannerCode = await closed;
    if (scannerDeadline !== null) clearTimeout(scannerDeadline);
    if (phaseOrCompletionExpiredNow(scannerPhaseDeadlineNanoseconds)) {
      return {completed: false, sensitiveDetected: true};
    }
    if (scannerTimedOut || scannerCode !== 0 || scannerErrBytes !== 0 ||
        scannerOutBytes > 4096) {
      return {completed: false, sensitiveDetected: true};
    }
    let result;
    try { result = strictJson(Buffer.concat(scannerOut).toString('utf8')); }
    catch (_error) { return {completed: false, sensitiveDetected: true}; }
    if (!exactKeys(result, ['secret_exposure_detected']) ||
        typeof result.secret_exposure_detected !== 'boolean') {
      return {completed: false, sensitiveDetected: true};
    }
    if (phaseOrCompletionExpiredNow(scannerPhaseDeadlineNanoseconds)) {
      return {completed: false, sensitiveDetected: true};
    }
    return {completed: true, sensitiveDetected: result.secret_exposure_detected};
  }

  if (!providerStarted && stdoutBytes === 0 && stderrBytes === 0) {
    terminalFailure(failureKind || 'process_start_failed');
    return;
  }
  const inspection = await scanOutput();
  stdoutChunks.length = 0;
  stderrChunks.length = 0;
  if (!inspection.completed) {
    terminalFailure('sensitive_output');
    return;
  }
  if (failureKind !== null) {
    terminalFailure(failureKind);
    return;
  }
  if (completionExpiredBeforeTerminalSuccess()) {
    terminalFailure('sensitive_output');
    return;
  }
  if (!finalized) {
    finalized = true;
    terminalSuccess(inspection.sensitiveDetected);
  }
}

process.stderr.write = () => false;
function emergencyFailClosed() {
  for (const child of [activeProvider, activeScanner]) {
    if (child === null || child.pid === undefined) continue;
    try { process.kill(-child.pid, 'SIGKILL'); } catch (_error) {}
  }
  terminalFailure('process_drain_failed');
}
process.on('uncaughtException', emergencyFailClosed);
process.on('unhandledRejection', emergencyFailClosed);
main().catch(emergencyFailClosed);
"""
