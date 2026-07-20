"""Container-local Claude OAuth credential operations with opaque evidence."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient

CLAUDE_CREDENTIAL_STORE_TMPFS_OPTIONS = (
    "/credential-store:rw,nosuid,nodev,noexec,uid=0,gid=0,mode=0711"
)
CLAUDE_CREDENTIAL_STORE_ROOT_CAPABILITIES = ("CHOWN", "DAC_READ_SEARCH")
CLAUDE_CONFIG_DIRECTORY = "/credential-store/.claude"
CLAUDE_CREDENTIAL_PATH = f"{CLAUDE_CONFIG_DIRECTORY}/.credentials.json"
FORCED_EXPIRY_ACCESS_SENTINEL = "AML_CLAUDE_EXPIRED_ACCESS_SENTINEL_V1"
_SAFE_CONTAINER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_MAXIMUM_SCANNED_OUTPUT_BYTES = 16 * 1024 * 1024


class ClaudeCredentialStoreAction(str, Enum):
    """Closed command vocabulary for the Claude credential store."""

    INITIALIZE = "initialize"
    INITIALIZE_PROJECT_OAUTH_OBSERVER = "initialize-project-oauth-observer"
    MATERIALIZATION_DIAGNOSTIC = "materialization-diagnostic"
    CREDENTIAL_STATE = "credential-state"
    CAPTURE = "capture"
    FORCE_EXPIRE = "force-expire"
    COMPARE = "compare"
    REGISTER_BOOTSTRAP_SECRETS = "register-bootstrap-secrets"
    SCAN_OUTPUT = "scan-output"
    SCAN_NONCREDENTIAL_WRITABLE_ROOTS = "scan-noncredential-writable-roots"


class ClaudeCredentialStorePhase(str, Enum):
    """The only three opaque observations used by the refresh check."""

    BASELINE = "baseline"
    EXPIRED = "expired"
    REFRESHED = "refreshed"


@dataclass(frozen=True)
class ClaudeCredentialStoreCommand:
    """One fixed Node command and the uid that must execute it."""

    run_as_uid: int
    arguments: tuple[str, ...]
    reads_stdin: bool

    def __repr__(self) -> str:
        return (
            "ClaudeCredentialStoreCommand("
            f"run_as_uid={self.run_as_uid}, arguments=<fixed-node-program>, "
            f"reads_stdin={self.reads_stdin})"
        )


class ClaudeCredentialStoreProgram:
    """Expose only fixed, provider-specific credential-store commands."""

    def __init__(self, *, script: str, agent_uid: int, root_uid: int) -> None:
        self._script = script
        self._agent_uid = agent_uid
        self._root_uid = root_uid

    def __repr__(self) -> str:
        return "ClaudeCredentialStoreProgram(<fixed-node-program>)"

    def command(
        self,
        action: ClaudeCredentialStoreAction,
        *,
        phase: ClaudeCredentialStorePhase | None = None,
    ) -> ClaudeCredentialStoreCommand:
        if not isinstance(action, ClaudeCredentialStoreAction):
            raise TypeError("action must be ClaudeCredentialStoreAction")
        if action is ClaudeCredentialStoreAction.CAPTURE:
            if not isinstance(phase, ClaudeCredentialStorePhase):
                raise ValueError("phase is required for a capture command")
            trailing_arguments = (phase.value,)
        else:
            if phase is not None:
                raise ValueError("phase is only valid for a capture command")
            trailing_arguments = ()
        run_as_uid = (
            self._agent_uid
            if action is ClaudeCredentialStoreAction.FORCE_EXPIRE
            else self._root_uid
        )
        return ClaudeCredentialStoreCommand(
            run_as_uid=run_as_uid,
            arguments=("node", "-e", self._script, action.value, *trailing_arguments),
            reads_stdin=action
            in {
                ClaudeCredentialStoreAction.REGISTER_BOOTSTRAP_SECRETS,
                ClaudeCredentialStoreAction.SCAN_OUTPUT,
            },
        )


def build_claude_credential_store_exec_arguments(
    *,
    container_name: str,
    command: ClaudeCredentialStoreCommand,
) -> tuple[str, ...]:
    """Place one fixed store command behind the Docker exec seam."""

    if (
        not isinstance(container_name, str)
        or _SAFE_CONTAINER_NAME.fullmatch(container_name) is None
    ):
        raise ValueError("container_name must be one safe Docker name")
    if not isinstance(command, ClaudeCredentialStoreCommand):
        raise TypeError("command must be ClaudeCredentialStoreCommand")
    return (
        "exec",
        *(("--interactive",) if command.reads_stdin else ()),
        "--user",
        str(command.run_as_uid),
        container_name,
        *command.arguments,
    )


class ClaudeContainerCredentialOutputScanner:
    """Return only exposure booleans from the fixed container-local scanner."""

    def __init__(
        self,
        *,
        docker: IsolatedDockerClient,
        container_name: str,
        runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    ) -> None:
        if not isinstance(docker, IsolatedDockerClient):
            raise TypeError("docker must be an IsolatedDockerClient")
        if (
            not isinstance(container_name, str)
            or _SAFE_CONTAINER_NAME.fullmatch(container_name) is None
        ):
            raise ValueError("container_name must be one safe Docker name")
        if not callable(runner):
            raise TypeError("runner must be callable")
        self._docker = docker
        self._container_name = container_name
        self._runner = runner
        self._initialized = False
        self.scan_count = 0
        self.secret_exposure_detected = False

    def __repr__(self) -> str:
        return "ClaudeContainerCredentialOutputScanner(<container-local>)"

    @property
    def initialized(self) -> bool:
        return self._initialized

    def initialize(self) -> bool:
        """Prove the exact scanner can read current and captured credentials."""

        if self._initialized:
            return True
        if self._scan_payload(b"") is not False:
            raise RuntimeError("Claude output scanner initialization failed")
        self._initialized = True
        return True

    def __call__(self, stdout: bytes, stderr: bytes) -> bool:
        if not self._initialized:
            raise RuntimeError("Claude output scanner is not initialized")
        if type(stdout) is not bytes or type(stderr) is not bytes:
            raise TypeError("captured provider streams must be bytes")
        if len(stdout) + len(stderr) + 1 > _MAXIMUM_SCANNED_OUTPUT_BYTES:
            raise ValueError("captured provider output exceeds the scanner limit")
        detected = self._scan_payload(stdout + b"\x00" + stderr)
        self.scan_count += 1
        self.secret_exposure_detected = self.secret_exposure_detected or detected
        return detected

    def _scan_payload(self, payload: bytes) -> bool:
        command = PRODUCTION_CLAUDE_CREDENTIAL_STORE.command(
            ClaudeCredentialStoreAction.SCAN_OUTPUT
        )
        completed = self._runner(
            [
                self._docker.executable,
                *build_claude_credential_store_exec_arguments(
                    container_name=self._container_name,
                    command=command,
                ),
            ],
            input=payload,
            capture_output=True,
            timeout=8.0,
            env=self._docker.subprocess_environment(),
            check=False,
        )
        if completed.returncode != 0 or completed.stderr:
            raise RuntimeError("Claude container output inspection failed")
        try:
            value = json.loads(completed.stdout)
        except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
            raise RuntimeError("Claude container output inspection failed") from None
        if (
            not isinstance(value, dict)
            or set(value) != {"secret_exposure_detected"}
            or type(value["secret_exposure_detected"]) is not bool
        ):
            raise RuntimeError("Claude container output inspection failed")
        return value["secret_exposure_detected"]


class ClaudeContainerBootstrapSecretRegistrar:
    """Register one-time bootstrap values without retaining or returning them."""

    def __init__(
        self,
        *,
        docker: IsolatedDockerClient,
        container_name: str,
        runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    ) -> None:
        if not isinstance(docker, IsolatedDockerClient):
            raise TypeError("docker must be an IsolatedDockerClient")
        if (
            not isinstance(container_name, str)
            or _SAFE_CONTAINER_NAME.fullmatch(container_name) is None
        ):
            raise ValueError("container_name must be one safe Docker name")
        if not callable(runner):
            raise TypeError("runner must be callable")
        self._docker = docker
        self._container_name = container_name
        self._runner = runner

    def __repr__(self) -> str:
        return "ClaudeContainerBootstrapSecretRegistrar(<container-local>)"

    def register(self, values: tuple[str, ...]) -> int:
        if (
            type(values) is not tuple
            or not 1 <= len(values) <= 32
            or len(set(values)) != len(values)
            or any(
                not isinstance(value, str)
                or "\x00" in value
                or not 16 <= len(value.encode("utf-8")) <= 4096
                for value in values
            )
        ):
            raise ValueError("bootstrap secrets must be unique bounded strings")
        payload = json.dumps(
            {"values": list(values)},
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        command = PRODUCTION_CLAUDE_CREDENTIAL_STORE.command(
            ClaudeCredentialStoreAction.REGISTER_BOOTSTRAP_SECRETS
        )
        completed = self._runner(
            [
                self._docker.executable,
                *build_claude_credential_store_exec_arguments(
                    container_name=self._container_name,
                    command=command,
                ),
            ],
            input=payload,
            capture_output=True,
            timeout=8.0,
            env=self._docker.subprocess_environment(),
            check=False,
        )
        if completed.returncode != 0 or completed.stderr:
            raise RuntimeError("Claude bootstrap secret registration failed")
        try:
            result = json.loads(completed.stdout)
        except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
            raise RuntimeError("Claude bootstrap secret registration failed") from None
        if (
            not isinstance(result, dict)
            or set(result) != {"registered", "registered_value_count"}
            or result["registered"] is not True
            or type(result["registered_value_count"]) is not int
            or result["registered_value_count"] < len(values)
            or result["registered_value_count"] > 64
        ):
            raise RuntimeError("Claude bootstrap secret registration failed")
        return result["registered_value_count"]


def build_synthetic_claude_credential_store_program(
    *,
    container_root: Path,
    agent_uid: int,
    root_uid: int,
) -> ClaudeCredentialStoreProgram:
    """Build the production program against a disposable synthetic root."""

    if not isinstance(container_root, Path) or not container_root.is_absolute():
        raise ValueError("container_root must be an absolute Path")
    if any(type(uid) is not int or uid < 0 for uid in (agent_uid, root_uid)):
        raise ValueError("credential-store uids must be non-negative integers")
    return _build_program(
        root_prefix=str(container_root),
        agent_uid=agent_uid,
        agent_gid=os.getgid(),
        root_uid=root_uid,
        root_gid=os.getgid(),
    )


def _build_program(
    *,
    root_prefix: str,
    agent_uid: int,
    agent_gid: int,
    root_uid: int,
    root_gid: int,
) -> ClaudeCredentialStoreProgram:
    configuration = json.dumps(
        {
            "rootPrefix": root_prefix,
            "agentUid": agent_uid,
            "agentGid": agent_gid,
            "rootUid": root_uid,
            "rootGid": root_gid,
            "forcedExpiryAccessSentinel": FORCED_EXPIRY_ACCESS_SENTINEL,
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return ClaudeCredentialStoreProgram(
        script=_NODE_PROGRAM_TEMPLATE.replace("__AML_CONFIGURATION__", configuration),
        agent_uid=agent_uid,
        root_uid=root_uid,
    )


_NODE_PROGRAM_TEMPLATE = r"""
'use strict';
const fs = require('fs');
const crypto = require('crypto');
const path = require('path');
const {TextDecoder} = require('util');
const configuration = __AML_CONFIGURATION__;

function resolved(absolutePath) {
  if (!absolutePath.startsWith('/')) throw new Error();
  return configuration.rootPrefix + absolutePath;
}

const credentialRoot = resolved('/credential-store');
const claudeStore = resolved('/credential-store/.claude');
const observerStore = resolved('/credential-store/.aml-claude-observer');
const credentialPath = resolved('/credential-store/.claude/.credentials.json');
const expiredTemporaryPath = resolved(
  '/credential-store/.claude/.credentials.json.aml-expired.tmp',
);
const bootstrapSecretPath = resolved(
  '/credential-store/.aml-claude-observer/bootstrap-secrets.json',
);
const bootstrapSecretTemporaryPath = resolved(
  '/credential-store/.aml-claude-observer/bootstrap-secrets.json.tmp',
);
const outsideRoots = [
  ['/home/agent', resolved('/home/agent')],
  ['/workspace', resolved('/workspace')],
  ['/tmp', resolved('/tmp')],
];
const maximumCredentialBytes = 1024 * 1024;
const maximumCapturedBytes = 16 * 1024 * 1024;
const maximumBootstrapRegistrationBytes = 128 * 1024;
const maximumOutsideEntries = 100000;
const maximumOutsideFileBytes = 64 * 1024 * 1024;
const maximumOutsideAggregateBytes = 1024 * 1024 * 1024;
const maximumCredentialJsonDepth = 128;
const maximumCredentialJsonTokens = 262144;
const phases = new Set(['baseline', 'expired', 'refreshed']);

function modeOf(stat) { return stat.mode & 0o777; }
function sameIdentity(left, right) {
  return left.dev === right.dev && left.ino === right.ino;
}
function requireEffectiveUid(expected) {
  if (typeof process.getuid !== 'function' || process.getuid() !== expected) throw new Error();
}
function requireDirectory(target, uid, mode) {
  const before = fs.lstatSync(target);
  if (!before.isDirectory() || before.isSymbolicLink() || before.uid !== uid ||
      modeOf(before) !== mode) throw new Error();
  const descriptor = fs.openSync(
    target,
    fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | fs.constants.O_NOFOLLOW,
  );
  try {
    const opened = fs.fstatSync(descriptor);
    const after = fs.lstatSync(target);
    if (!opened.isDirectory() || !after.isDirectory() ||
        !sameIdentity(before, opened) || !sameIdentity(opened, after) ||
        opened.uid !== uid || after.uid !== uid ||
        modeOf(opened) !== mode || modeOf(after) !== mode) throw new Error();
  } finally {
    fs.closeSync(descriptor);
  }
}
function createPrivateDirectory(target, uid, gid) {
  fs.mkdirSync(target, {mode: 0o700});
  fs.chmodSync(target, 0o700);
  fs.chownSync(target, uid, gid);
  requireDirectory(target, uid, 0o700);
}
function requireAbsent(target) {
  try {
    fs.lstatSync(target);
  } catch (error) {
    if (error && error.code === 'ENOENT') return;
    throw error;
  }
  throw new Error();
}
function requireRegularFileStat(value, uid, mode) {
  if (!value.isFile() || value.isSymbolicLink() || value.uid !== uid ||
      modeOf(value) !== mode || value.nlink !== 1 || value.size < 1 ||
      value.size > maximumCredentialBytes) throw new Error();
}
function unchangedRegularFileStat(before, after) {
  return sameIdentity(before, after) && before.mode === after.mode &&
    before.uid === after.uid && before.gid === after.gid &&
    before.nlink === after.nlink && before.size === after.size &&
    before.mtimeMs === after.mtimeMs && before.ctimeMs === after.ctimeMs;
}
function readValidatedFile(target, uid, mode) {
  const before = fs.lstatSync(target);
  requireRegularFileStat(before, uid, mode);
  const descriptor = fs.openSync(target, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
  try {
    const opened = fs.fstatSync(descriptor);
    requireRegularFileStat(opened, uid, mode);
    if (!unchangedRegularFileStat(before, opened)) throw new Error();
    const content = fs.readFileSync(descriptor);
    const afterDescriptor = fs.fstatSync(descriptor);
    const afterPath = fs.lstatSync(target);
    requireRegularFileStat(afterDescriptor, uid, mode);
    requireRegularFileStat(afterPath, uid, mode);
    if (!unchangedRegularFileStat(opened, afterDescriptor) ||
        !unchangedRegularFileStat(opened, afterPath) ||
        content.length !== opened.size) throw new Error();
    return content;
  } finally {
    fs.closeSync(descriptor);
  }
}
function locateCredentialValueTokens(content) {
  if (!Buffer.isBuffer(content) || content.length < 1 ||
      content.length > maximumCredentialBytes) throw new Error();
  const text = new TextDecoder(
    'utf-8',
    {fatal: true, ignoreBOM: true},
  ).decode(content);
  let cursor = 0;
  let tokenCount = 0;
  let oauthObjectLocated = false;
  let accessTokenLocation = null;
  let expiresAtLocation = null;

  function countToken() {
    tokenCount += 1;
    if (tokenCount > maximumCredentialJsonTokens) throw new Error();
  }
  function skipWhitespace() {
    while (cursor < text.length &&
        (text[cursor] === ' ' || text[cursor] === '\t' ||
         text[cursor] === '\n' || text[cursor] === '\r')) cursor += 1;
  }
  function parseStringToken() {
    countToken();
    const start = cursor;
    if (text[cursor] !== '"') throw new Error();
    cursor += 1;
    while (cursor < text.length) {
      const character = text[cursor];
      if (character === '"') {
        cursor += 1;
        const raw = text.slice(start, cursor);
        const value = JSON.parse(raw);
        if (typeof value !== 'string') throw new Error();
        return {start, end: cursor, kind: 'string', value};
      }
      if (character === '\\') {
        cursor += 1;
        if (cursor >= text.length) throw new Error();
        const escape = text[cursor];
        if (escape === 'u') {
          if (!/^[0-9A-Fa-f]{4}$/.test(text.slice(cursor + 1, cursor + 5))) {
            throw new Error();
          }
          cursor += 5;
          continue;
        }
        if (!'"\\/bfnrt'.includes(escape)) throw new Error();
        cursor += 1;
        continue;
      }
      if (text.charCodeAt(cursor) < 0x20) throw new Error();
      cursor += 1;
    }
    throw new Error();
  }
  function parseNumberToken() {
    countToken();
    const start = cursor;
    if (text[cursor] === '-') cursor += 1;
    if (text[cursor] === '0') {
      cursor += 1;
      if (/[0-9]/.test(text[cursor] || '')) throw new Error();
    } else {
      if (!/[1-9]/.test(text[cursor] || '')) throw new Error();
      while (/[0-9]/.test(text[cursor] || '')) cursor += 1;
    }
    if (text[cursor] === '.') {
      cursor += 1;
      if (!/[0-9]/.test(text[cursor] || '')) throw new Error();
      while (/[0-9]/.test(text[cursor] || '')) cursor += 1;
    }
    if (text[cursor] === 'e' || text[cursor] === 'E') {
      cursor += 1;
      if (text[cursor] === '+' || text[cursor] === '-') cursor += 1;
      if (!/[0-9]/.test(text[cursor] || '')) throw new Error();
      while (/[0-9]/.test(text[cursor] || '')) cursor += 1;
    }
    return {start, end: cursor, kind: 'number'};
  }
  function parseLiteralToken(literal, kind) {
    countToken();
    const start = cursor;
    if (text.slice(cursor, cursor + literal.length) !== literal) throw new Error();
    cursor += literal.length;
    return {start, end: cursor, kind};
  }
  function parseArray(depth) {
    if (depth > maximumCredentialJsonDepth || text[cursor] !== '[') {
      throw new Error();
    }
    countToken();
    const start = cursor;
    cursor += 1;
    skipWhitespace();
    if (text[cursor] === ']') {
      cursor += 1;
      return {start, end: cursor, kind: 'array'};
    }
    while (true) {
      parseValue(depth + 1, 'other');
      skipWhitespace();
      if (text[cursor] === ']') {
        cursor += 1;
        return {start, end: cursor, kind: 'array'};
      }
      if (text[cursor] !== ',') throw new Error();
      cursor += 1;
      skipWhitespace();
    }
  }
  function parseObject(depth, context) {
    if (depth > maximumCredentialJsonDepth || text[cursor] !== '{') {
      throw new Error();
    }
    countToken();
    const start = cursor;
    const seenKeys = new Set();
    cursor += 1;
    skipWhitespace();
    if (text[cursor] === '}') {
      cursor += 1;
      return {start, end: cursor, kind: 'object'};
    }
    while (true) {
      const key = parseStringToken();
      if (seenKeys.has(key.value)) throw new Error();
      seenKeys.add(key.value);
      skipWhitespace();
      if (text[cursor] !== ':') throw new Error();
      cursor += 1;
      skipWhitespace();
      const childContext = (
        context === 'root' && key.value === 'claudeAiOauth'
      ) ? 'oauth' : 'other';
      const value = parseValue(depth + 1, childContext);
      if (context === 'root' && key.value === 'claudeAiOauth') {
        if (oauthObjectLocated || value.kind !== 'object') throw new Error();
        oauthObjectLocated = true;
      } else if (context === 'oauth' && key.value === 'accessToken') {
        if (accessTokenLocation !== null || value.kind !== 'string') throw new Error();
        accessTokenLocation = {start: value.start, end: value.end};
      } else if (context === 'oauth' && key.value === 'expiresAt') {
        if (expiresAtLocation !== null || value.kind !== 'number') throw new Error();
        expiresAtLocation = {start: value.start, end: value.end};
      }
      skipWhitespace();
      if (text[cursor] === '}') {
        cursor += 1;
        return {start, end: cursor, kind: 'object'};
      }
      if (text[cursor] !== ',') throw new Error();
      cursor += 1;
      skipWhitespace();
    }
  }
  function parseValue(depth, context) {
    if (depth > maximumCredentialJsonDepth || cursor >= text.length) {
      throw new Error();
    }
    const character = text[cursor];
    if (character === '{') return parseObject(depth, context);
    if (character === '[') return parseArray(depth);
    if (character === '"') return parseStringToken();
    if (character === '-' || /[0-9]/.test(character)) return parseNumberToken();
    if (character === 't') return parseLiteralToken('true', 'boolean');
    if (character === 'f') return parseLiteralToken('false', 'boolean');
    if (character === 'n') return parseLiteralToken('null', 'null');
    throw new Error();
  }

  skipWhitespace();
  const root = parseValue(0, 'root');
  skipWhitespace();
  if (root.kind !== 'object' || cursor !== text.length ||
      !oauthObjectLocated || accessTokenLocation === null ||
      expiresAtLocation === null) throw new Error();
  return {
    text,
    accessTokenLocation,
    expiresAtLocation,
  };
}
function parseCredential(content) {
  const lexical = locateCredentialValueTokens(content);
  const document = JSON.parse(lexical.text);
  if (document === null || typeof document !== 'object' || Array.isArray(document)) {
    throw new Error();
  }
  const oauth = document.claudeAiOauth;
  if (oauth === null || typeof oauth !== 'object' || Array.isArray(oauth)) throw new Error();
  return {document, oauth, lexical};
}
function stateOf(oauth) {
  return {
    access_present: typeof oauth.accessToken === 'string' &&
      Buffer.byteLength(oauth.accessToken, 'utf8') >= 16,
    client_id_present: typeof oauth.clientId === 'string' && oauth.clientId.length > 0,
    expiry_present: typeof oauth.expiresAt === 'number' &&
      Number.isFinite(oauth.expiresAt) && oauth.expiresAt > 0,
    refresh_present: typeof oauth.refreshToken === 'string' &&
      Buffer.byteLength(oauth.refreshToken, 'utf8') >= 16,
    scopes_present: Array.isArray(oauth.scopes) && oauth.scopes.length > 0 &&
      oauth.scopes.every(value => typeof value === 'string' && value.length > 0),
    subscription_type_present: typeof oauth.subscriptionType === 'string' &&
      oauth.subscriptionType.length > 0,
  };
}
function requireRequiredState(oauth) {
  const state = stateOf(oauth);
  if (state.access_present !== true || state.refresh_present !== true ||
      state.expiry_present !== true || state.scopes_present !== true) throw new Error();
  return state;
}
function forcedExpiryCredential(content) {
  const parsed = parseCredential(content);
  requireRequiredState(parsed.oauth);
  const replacements = [
    {
      ...parsed.lexical.accessTokenLocation,
      value: JSON.stringify(configuration.forcedExpiryAccessSentinel),
    },
    {
      ...parsed.lexical.expiresAtLocation,
      value: '1',
    },
  ].sort((left, right) => right.start - left.start);
  let replaced = parsed.lexical.text;
  for (const replacement of replacements) {
    if (replacement.start < 0 || replacement.end <= replacement.start ||
        replacement.end > replaced.length) throw new Error();
    replaced = replaced.slice(0, replacement.start) +
      replacement.value + replaced.slice(replacement.end);
  }
  return {
    content: Buffer.from(replaced, 'utf8'),
    parsed,
  };
}
function writeExclusive(target, content, uid, gid, mode) {
  requireAbsent(target);
  let descriptor = null;
  let completed = false;
  try {
    descriptor = fs.openSync(
      target,
      fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL |
        fs.constants.O_NOFOLLOW,
      mode,
    );
    fs.fchmodSync(descriptor, mode);
    fs.fchownSync(descriptor, uid, gid);
    fs.writeFileSync(descriptor, content);
    fs.fsyncSync(descriptor);
    const written = fs.fstatSync(descriptor);
    if (!written.isFile() || written.uid !== uid || modeOf(written) !== mode ||
        written.nlink !== 1 || written.size !== content.length) throw new Error();
    fs.closeSync(descriptor);
    descriptor = null;
    const named = fs.lstatSync(target);
    requireRegularFileStat(named, uid, mode);
    completed = true;
  } finally {
    if (descriptor !== null) {
      try { fs.closeSync(descriptor); } catch (_error) {}
    }
    if (!completed) {
      try { fs.unlinkSync(target); } catch (_error) {}
    }
  }
}
function updateDigestField(digest, value) {
  const bytes = Buffer.isBuffer(value) ? value : Buffer.from(String(value), 'utf8');
  const size = Buffer.alloc(8);
  size.writeBigUInt64BE(BigInt(bytes.length));
  digest.update(size);
  digest.update(bytes);
}
function hashOutsideEntry(digest, target, logicalPath, budget, sensitiveNeedles) {
  budget.entryCount += 1;
  if (budget.entryCount > maximumOutsideEntries) throw new Error();
  const before = fs.lstatSync(target);
  if (before.isSymbolicLink()) throw new Error();
  updateDigestField(digest, logicalPath);
  updateDigestField(digest, before.mode);
  updateDigestField(digest, before.uid);
  updateDigestField(digest, before.gid);
  updateDigestField(digest, before.dev);
  updateDigestField(digest, before.ino);
  updateDigestField(digest, before.nlink);
  updateDigestField(digest, before.mtimeMs);
  updateDigestField(digest, before.ctimeMs);
  if (before.isDirectory()) {
    updateDigestField(digest, 'directory');
    const descriptor = fs.openSync(
      target,
      fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | fs.constants.O_NOFOLLOW,
    );
    try {
      const opened = fs.fstatSync(descriptor);
      if (!opened.isDirectory() || !unchangedOutsideStat(before, opened)) throw new Error();
      const descriptorPath = configuration.rootPrefix === ''
        ? '/proc/self/fd/' + descriptor
        : target;
      const entries = [];
      const remainingEntryBudget = maximumOutsideEntries - budget.entryCount;
      const directory = fs.opendirSync(descriptorPath);
      try {
        while (true) {
          const directoryEntry = directory.readSync();
          if (directoryEntry === null) break;
          if (entries.length >= remainingEntryBudget) throw new Error();
          const entry = directoryEntry.name;
          if (typeof entry !== 'string' || entry === '.' || entry === '..' ||
              entry.includes('\0')) throw new Error();
          entries.push(entry);
        }
      } finally {
        directory.closeSync();
      }
      entries.sort();
      for (const entry of entries) {
        const childExposed = hashOutsideEntry(
          digest,
          path.join(descriptorPath, entry),
          logicalPath + '/' + entry,
          budget,
          sensitiveNeedles,
        );
        budget.knownSecretExposureDetected =
          childExposed || budget.knownSecretExposureDetected;
      }
      const afterDescriptor = fs.fstatSync(descriptor);
      const afterPath = fs.lstatSync(target);
      if (!unchangedOutsideStat(opened, afterDescriptor) ||
          !unchangedOutsideStat(opened, afterPath)) throw new Error();
    } finally {
      fs.closeSync(descriptor);
    }
    return budget.knownSecretExposureDetected;
  }
  if (!before.isFile()) throw new Error();
  if (before.size > maximumOutsideFileBytes) throw new Error();
  budget.totalFileBytes += before.size;
  if (budget.totalFileBytes > maximumOutsideAggregateBytes) throw new Error();
  updateDigestField(digest, 'file');
  updateDigestField(digest, before.size);
  const descriptor = fs.openSync(target, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
  try {
    const opened = fs.fstatSync(descriptor);
    if (!opened.isFile() || !unchangedOutsideStat(before, opened)) throw new Error();
    const content = fs.readFileSync(descriptor);
    const afterDescriptor = fs.fstatSync(descriptor);
    const afterPath = fs.lstatSync(target);
    if (content.length !== opened.size ||
        !unchangedOutsideStat(opened, afterDescriptor) ||
        !unchangedOutsideStat(opened, afterPath)) throw new Error();
    digest.update(content);
    for (const needle of sensitiveNeedles) {
      if (needle.length > 0 && content.includes(needle)) {
        budget.knownSecretExposureDetected = true;
      }
    }
  } finally {
    fs.closeSync(descriptor);
  }
  return budget.knownSecretExposureDetected;
}
function unchangedOutsideStat(before, after) {
  return before.dev === after.dev && before.ino === after.ino &&
    before.mode === after.mode && before.uid === after.uid && before.gid === after.gid &&
    before.nlink === after.nlink && before.size === after.size &&
    before.mtimeMs === after.mtimeMs && before.ctimeMs === after.ctimeMs;
}
function inspectOutsideRoots(sensitiveNeedles) {
  if (!Array.isArray(sensitiveNeedles) ||
      sensitiveNeedles.some(value => !Buffer.isBuffer(value) || value.length < 1)) {
    throw new Error();
  }
  const digest = crypto.createHash('sha256');
  const budget = {
    entryCount: 0,
    totalFileBytes: 0,
    knownSecretExposureDetected: false,
  };
  for (const [logicalPath, target] of outsideRoots) {
    const rootExposed = hashOutsideEntry(
      digest,
      target,
      logicalPath,
      budget,
      sensitiveNeedles,
    );
    budget.knownSecretExposureDetected =
      rootExposed || budget.knownSecretExposureDetected;
  }
  return {
    digest: Buffer.from(digest.digest('hex'), 'ascii'),
    knownSecretExposureDetected: budget.knownSecretExposureDetected,
  };
}
function outsideSnapshot() {
  return inspectOutsideRoots([]).digest;
}
function initialize() {
  requireEffectiveUid(configuration.rootUid);
  requireDirectory(credentialRoot, configuration.rootUid, 0o711);
  createPrivateDirectory(
    claudeStore,
    configuration.agentUid,
    configuration.agentGid,
  );
  createPrivateDirectory(
    observerStore,
    configuration.rootUid,
    configuration.rootGid,
  );
  process.stdout.write(JSON.stringify({initialized: true}));
}
function initializeProjectOauthObserver() {
  requireEffectiveUid(configuration.rootUid);
  requireDirectory(credentialRoot, configuration.rootUid, 0o711);
  requireDirectory(claudeStore, configuration.agentUid, 0o700);
  const {oauth} = parseCredential(
    readValidatedFile(credentialPath, configuration.agentUid, 0o600),
  );
  requireRequiredState(oauth);
  createPrivateDirectory(
    observerStore,
    configuration.rootUid,
    configuration.rootGid,
  );
  process.stdout.write(JSON.stringify({initialized: true}));
}
function materializationDiagnostic() {
  requireEffectiveUid(configuration.rootUid);
  requireDirectory(credentialRoot, configuration.rootUid, 0o711);
  const result = {
    credential_state_probe_completed: true,
    credential_file_exists: false,
    credential_root_closed: false,
    credential_metadata_valid: false,
    credential_required_fields_present: false,
    credential_scope_nonempty: false,
    credential_scope_contains_user_inference: false,
  };
  try {
    requireDirectory(claudeStore, configuration.agentUid, 0o700);
    result.credential_root_closed =
      JSON.stringify(fs.readdirSync(claudeStore).sort()) ===
      JSON.stringify(['.credentials.json']);
  } catch (_rootError) {}
  try {
    fs.lstatSync(credentialPath);
    result.credential_file_exists = true;
  } catch (error) {
    if (!error || error.code !== 'ENOENT') throw error;
  }
  if (result.credential_file_exists) {
    let content = null;
    try {
      content = readValidatedFile(credentialPath, configuration.agentUid, 0o600);
      result.credential_metadata_valid = true;
      try {
        const {oauth} = parseCredential(content);
        const state = stateOf(oauth);
        result.credential_required_fields_present =
          state.access_present === true &&
          state.refresh_present === true &&
          state.expiry_present === true &&
          Array.isArray(oauth.scopes);
        result.credential_scope_nonempty = state.scopes_present === true;
        result.credential_scope_contains_user_inference =
          result.credential_required_fields_present &&
          result.credential_scope_nonempty &&
          oauth.scopes.includes('user:inference');
      } catch (_documentError) {}
    } catch (_metadataError) {
    } finally {
      if (Buffer.isBuffer(content)) content.fill(0);
    }
  }
  process.stdout.write(JSON.stringify(result));
}
function credentialState() {
  requireEffectiveUid(configuration.rootUid);
  requireDirectory(credentialRoot, configuration.rootUid, 0o711);
  requireDirectory(claudeStore, configuration.agentUid, 0o700);
  requireDirectory(observerStore, configuration.rootUid, 0o700);
  const {oauth} = parseCredential(
    readValidatedFile(credentialPath, configuration.agentUid, 0o600),
  );
  process.stdout.write(JSON.stringify(stateOf(oauth)));
}
function capture(phase) {
  requireEffectiveUid(configuration.rootUid);
  if (!phases.has(phase)) throw new Error();
  requireDirectory(credentialRoot, configuration.rootUid, 0o711);
  requireDirectory(claudeStore, configuration.agentUid, 0o700);
  requireDirectory(observerStore, configuration.rootUid, 0o700);
  const credential = readValidatedFile(credentialPath, configuration.agentUid, 0o600);
  requireRequiredState(parseCredential(credential).oauth);
  writeExclusive(
    path.join(observerStore, phase + '.credentials.json'),
    credential,
    configuration.rootUid,
    configuration.rootGid,
    0o400,
  );
  process.stdout.write(JSON.stringify({captured: true}));
}
function forceExpire() {
  requireEffectiveUid(configuration.agentUid);
  requireDirectory(claudeStore, configuration.agentUid, 0o700);
  const outsideBefore = outsideSnapshot();
  const credential = readValidatedFile(
    credentialPath,
    configuration.agentUid,
    0o600,
  );
  const forced = forcedExpiryCredential(credential);
  const replacement = forced.content;
  writeExclusive(
    expiredTemporaryPath,
    replacement,
    configuration.agentUid,
    configuration.agentGid,
    0o600,
  );
  try {
    fs.renameSync(expiredTemporaryPath, credentialPath);
  } catch (error) {
    try { fs.unlinkSync(expiredTemporaryPath); } catch (_cleanupError) {}
    throw error;
  }
  const directory = fs.openSync(
    claudeStore,
    fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | fs.constants.O_NOFOLLOW,
  );
  try { fs.fsyncSync(directory); } finally { fs.closeSync(directory); }
  const verified = parseCredential(
    readValidatedFile(credentialPath, configuration.agentUid, 0o600),
  );
  if (!replacement.equals(
        readValidatedFile(credentialPath, configuration.agentUid, 0o600),
      ) ||
      verified.oauth.accessToken !== configuration.forcedExpiryAccessSentinel ||
      verified.oauth.expiresAt !== 1) throw new Error();
  let outsideUnchanged = false;
  try {
    outsideUnchanged = outsideBefore.equals(outsideSnapshot());
  } catch (_outsideError) {
    outsideUnchanged = false;
  }
  process.stdout.write(JSON.stringify({
    forced_expiry_applied: true,
    noncredential_writable_roots_unchanged_during_forced_expiry: outsideUnchanged,
  }));
}
function compare() {
  requireEffectiveUid(configuration.rootUid);
  requireDirectory(observerStore, configuration.rootUid, 0o700);
  const credentials = {};
  for (const phase of phases) {
    credentials[phase] = readValidatedFile(
      path.join(observerStore, phase + '.credentials.json'),
      configuration.rootUid,
      0o400,
    );
  }
  const forcedBaseline = forcedExpiryCredential(credentials.baseline);
  const baseline = forcedBaseline.parsed;
  const expired = parseCredential(credentials.expired);
  const refreshed = parseCredential(credentials.refreshed);
  requireRequiredState(baseline.oauth);
  requireRequiredState(expired.oauth);
  requireRequiredState(refreshed.oauth);
  const forcedExactMarker =
    forcedBaseline.content.equals(credentials.expired);
  process.stdout.write(JSON.stringify({
    credential_changed_by_forced_expiry: forcedExactMarker &&
      !credentials.baseline.equals(credentials.expired),
    credential_changed_by_provider_refresh:
      !credentials.expired.equals(credentials.refreshed),
    refreshed_access_rotated:
      refreshed.oauth.accessToken !== expired.oauth.accessToken &&
      refreshed.oauth.accessToken !== configuration.forcedExpiryAccessSentinel,
    refreshed_expiry_rotated:
      refreshed.oauth.expiresAt !== expired.oauth.expiresAt && refreshed.oauth.expiresAt > 1,
    refresh_token_rotated:
      refreshed.oauth.refreshToken !== baseline.oauth.refreshToken,
  }));
}
function sensitiveEncodings(value) {
  const raw = Buffer.from(value, 'utf8');
  const base64 = raw.toString('base64');
  return [
    raw,
    Buffer.from(encodeURIComponent(value), 'utf8'),
    Buffer.from(base64, 'ascii'),
    Buffer.from(base64.replace(/=+$/, ''), 'ascii'),
    Buffer.from(raw.toString('base64url'), 'ascii'),
    Buffer.from(raw.toString('hex'), 'ascii'),
    Buffer.from(raw.toString('hex').toUpperCase(), 'ascii'),
  ];
}
function credentialSensitiveStrings() {
  const documents = [
    parseCredential(
      readValidatedFile(credentialPath, configuration.agentUid, 0o600),
    ),
  ];
  for (const entry of fs.readdirSync(observerStore).sort()) {
    if (entry === 'bootstrap-secrets.json') continue;
    if (!/^(baseline|expired|refreshed)\.credentials\.json$/.test(entry)) {
      throw new Error();
    }
    documents.push(parseCredential(readValidatedFile(
      path.join(observerStore, entry),
      configuration.rootUid,
      0o400,
    )));
  }
  const sensitiveStrings = new Set();
  for (const {oauth} of documents) {
    for (const value of [oauth.accessToken, oauth.refreshToken]) {
      if (typeof value === 'string' && Buffer.byteLength(value, 'utf8') >= 16) {
        sensitiveStrings.add(value);
      }
    }
  }
  for (const value of readRegisteredBootstrapSecrets()) sensitiveStrings.add(value);
  if (sensitiveStrings.size === 0) throw new Error();
  return sensitiveStrings;
}
function uniqueSensitiveNeedles(sensitiveStrings) {
  const unique = new Map();
  for (const value of sensitiveStrings) {
    for (const encoding of sensitiveEncodings(value)) {
      if (encoding.length > 0) unique.set(encoding.toString('hex'), encoding);
    }
  }
  if (unique.size === 0) throw new Error();
  return [...unique.values()];
}
function readBoundedStandardInput(maximumBytes = maximumCapturedBytes) {
  if (!Number.isInteger(maximumBytes) || maximumBytes < 1) throw new Error();
  const chunks = [];
  const buffer = Buffer.alloc(64 * 1024);
  let total = 0;
  while (true) {
    const count = fs.readSync(
      0,
      buffer,
      0,
      Math.min(buffer.length, maximumBytes + 1 - total),
      null,
    );
    if (count === 0) return Buffer.concat(chunks, total);
    total += count;
    if (total > maximumBytes) throw new Error();
    chunks.push(Buffer.from(buffer.subarray(0, count)));
  }
}
function parseBootstrapSecretDocument(content) {
  const document = JSON.parse(content.toString('utf8'));
  if (!document || Array.isArray(document) || typeof document !== 'object' ||
      Object.keys(document).length !== 1 || !Array.isArray(document.values) ||
      document.values.length < 1 || document.values.length > 64) throw new Error();
  const unique = new Set();
  for (const value of document.values) {
    if (typeof value !== 'string' || value.includes('\0')) throw new Error();
    const size = Buffer.byteLength(value, 'utf8');
    if (size < 16 || size > 4096 || unique.has(value)) throw new Error();
    unique.add(value);
  }
  return [...unique];
}
function readRegisteredBootstrapSecrets() {
  try {
    return parseBootstrapSecretDocument(
      readValidatedFile(bootstrapSecretPath, configuration.rootUid, 0o400),
    );
  } catch (error) {
    if (error && error.code === 'ENOENT') return [];
    throw error;
  }
}
function registerBootstrapSecrets() {
  requireEffectiveUid(configuration.rootUid);
  requireDirectory(observerStore, configuration.rootUid, 0o700);
  const incoming = parseBootstrapSecretDocument(
    readBoundedStandardInput(maximumBootstrapRegistrationBytes),
  );
  const merged = [...new Set([...readRegisteredBootstrapSecrets(), ...incoming])];
  if (merged.length > 64) throw new Error();
  requireAbsent(bootstrapSecretTemporaryPath);
  writeExclusive(
    bootstrapSecretTemporaryPath,
    Buffer.from(JSON.stringify({values: merged}), 'utf8'),
    configuration.rootUid,
    configuration.rootGid,
    0o400,
  );
  try {
    fs.renameSync(bootstrapSecretTemporaryPath, bootstrapSecretPath);
  } catch (error) {
    try { fs.unlinkSync(bootstrapSecretTemporaryPath); } catch (_cleanupError) {}
    throw error;
  }
  const directory = fs.openSync(
    observerStore,
    fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | fs.constants.O_NOFOLLOW,
  );
  try { fs.fsyncSync(directory); } finally { fs.closeSync(directory); }
  const verified = readRegisteredBootstrapSecrets();
  if (JSON.stringify(verified) !== JSON.stringify(merged)) throw new Error();
  process.stdout.write(JSON.stringify({
    registered: true,
    registered_value_count: verified.length,
  }));
}
function scanOutput() {
  requireEffectiveUid(configuration.rootUid);
  requireDirectory(observerStore, configuration.rootUid, 0o700);
  const sensitiveStrings = credentialSensitiveStrings();
  const captured = readBoundedStandardInput();
  let exposed = false;
  for (const value of sensitiveStrings) {
    for (const encoding of sensitiveEncodings(value)) {
      if (encoding.length > 0 && captured.includes(encoding)) exposed = true;
    }
  }
  process.stdout.write(JSON.stringify({secret_exposure_detected: exposed}));
}
function scanNoncredentialWritableRoots() {
  requireEffectiveUid(configuration.rootUid);
  requireDirectory(credentialRoot, configuration.rootUid, 0o711);
  requireDirectory(claudeStore, configuration.agentUid, 0o700);
  requireDirectory(observerStore, configuration.rootUid, 0o700);
  const sensitiveNeedles = uniqueSensitiveNeedles(credentialSensitiveStrings());
  const inspection = inspectOutsideRoots(sensitiveNeedles);
  process.stdout.write(JSON.stringify({
    scan_completed: true,
    known_secret_exposure_detected: inspection.knownSecretExposureDetected,
  }));
}

try {
  const action = process.argv[1];
  if (action === 'initialize' && process.argv.length === 2) initialize();
  else if (
    action === 'initialize-project-oauth-observer' &&
    process.argv.length === 2
  ) initializeProjectOauthObserver();
  else if (
    action === 'materialization-diagnostic' &&
    process.argv.length === 2
  ) materializationDiagnostic();
  else if (action === 'credential-state' && process.argv.length === 2) credentialState();
  else if (action === 'capture' && process.argv.length === 3) capture(process.argv[2]);
  else if (action === 'force-expire' && process.argv.length === 2) forceExpire();
  else if (action === 'compare' && process.argv.length === 2) compare();
  else if (action === 'register-bootstrap-secrets' && process.argv.length === 2) {
    registerBootstrapSecrets();
  }
  else if (action === 'scan-output' && process.argv.length === 2) scanOutput();
  else if (
    action === 'scan-noncredential-writable-roots' &&
    process.argv.length === 2
  ) scanNoncredentialWritableRoots();
  else throw new Error();
} catch (_error) {
  process.exitCode = 2;
}
""".strip()


PRODUCTION_CLAUDE_CREDENTIAL_STORE = _build_program(
    root_prefix="",
    agent_uid=10001,
    agent_gid=10001,
    root_uid=0,
    root_gid=0,
)
