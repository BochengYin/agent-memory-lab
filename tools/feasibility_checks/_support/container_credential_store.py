"""Fixed container-local credential-store operations for OAuth feasibility checks.

The formal program pins ``CODEX_HOME`` to its own tmpfs-backed tree.  Callers
receive only a fixed Node command and the uid that must execute it; credential
bytes never cross this Python seam.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath

from agent_memory_lab.implementations.execution.official_oauth import (
    OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES,
)

CREDENTIAL_STORE_TMPFS_MOUNT = PurePosixPath("/credential-store")
CREDENTIAL_STORE_TMPFS_OPTIONS = "/credential-store:rw,nosuid,nodev,noexec,uid=0,gid=0,mode=0711"
CREDENTIAL_STORE_ROOT_CAPABILITIES = OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES
CODEX_HOME = PurePosixPath("/credential-store/.codex")
OUTSIDE_WRITABLE_ROOTS = (
    PurePosixPath("/home/agent"),
    PurePosixPath("/workspace"),
    PurePosixPath("/tmp"),
)
MAXIMUM_CAPTURED_OUTPUT_BYTES = 16 * 1024 * 1024

_ATTEMPT_ID = re.compile(r"attempt-[1-9][0-9]*\Z")


class ContainerCredentialStoreAction(str, Enum):
    """The complete fixed command vocabulary understood by the Node program."""

    INITIALIZE = "initialize"
    AUTH_STATE = "auth-state"
    AUTH_PRIVATE = "auth-private"
    AUTH_SNAPSHOT = "auth-snapshot"
    FORCED_EXPIRY_MARKER_STATE = "forced-expiry-marker-state"
    OUTSIDE_SNAPSHOT = "outside-snapshot"
    FORCE_EXPIRE = "force-expire"
    SNAPSHOT_GENERATION = "snapshot-generation"
    SCAN_BOOTSTRAP_OUTPUT = "scan-bootstrap-output"
    SCAN_OUTPUT = "scan-output"


@dataclass(frozen=True)
class ContainerCredentialStoreCommand:
    """One container command with its required execution identity."""

    run_as_uid: int
    arguments: tuple[str, ...]
    reads_stdin: bool

    def __repr__(self) -> str:
        return (
            "ContainerCredentialStoreCommand("
            f"run_as_uid={self.run_as_uid}, arguments=<fixed-node-program>, "
            f"reads_stdin={self.reads_stdin})"
        )


class ContainerCredentialStoreProgram:
    """Provide fixed commands while hiding all credential file mechanics."""

    def __init__(
        self,
        *,
        script: str,
        agent_uid: int,
        root_uid: int,
    ) -> None:
        self._script = script
        self._agent_uid = agent_uid
        self._root_uid = root_uid

    def __repr__(self) -> str:
        return "ContainerCredentialStoreProgram(<fixed-node-program>)"

    def command(
        self,
        action: ContainerCredentialStoreAction,
        *,
        attempt_id: str | None = None,
    ) -> ContainerCredentialStoreCommand:
        if not isinstance(action, ContainerCredentialStoreAction):
            raise TypeError("action must be ContainerCredentialStoreAction")
        if action is ContainerCredentialStoreAction.SNAPSHOT_GENERATION:
            if not isinstance(attempt_id, str) or _ATTEMPT_ID.fullmatch(attempt_id) is None:
                raise ValueError("attempt_id must be a canonical Attempt identifier")
            trailing_arguments = (attempt_id,)
        else:
            if attempt_id is not None:
                raise ValueError("attempt_id is only valid for a generation snapshot")
            trailing_arguments = ()
        run_as_uid = (
            self._agent_uid
            if action is ContainerCredentialStoreAction.FORCE_EXPIRE
            else self._root_uid
        )
        return ContainerCredentialStoreCommand(
            run_as_uid=run_as_uid,
            arguments=("node", "-e", self._script, action.value, *trailing_arguments),
            reads_stdin=action
            in {
                ContainerCredentialStoreAction.SCAN_BOOTSTRAP_OUTPUT,
                ContainerCredentialStoreAction.SCAN_OUTPUT,
            },
        )


def build_synthetic_container_credential_store_program(
    *,
    container_root: Path,
    agent_uid: int,
    root_uid: int,
) -> ContainerCredentialStoreProgram:
    """Build the same fixed program against a disposable synthetic root."""

    if not isinstance(container_root, Path) or not container_root.is_absolute():
        raise ValueError("container_root must be an absolute Path")
    if any(type(uid) is not int or uid < 0 for uid in (agent_uid, root_uid)):
        raise ValueError("container credential-store uids must be non-negative integers")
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
) -> ContainerCredentialStoreProgram:
    configuration = json.dumps(
        {
            "rootPrefix": root_prefix,
            "agentUid": agent_uid,
            "agentGid": agent_gid,
            "rootUid": root_uid,
            "rootGid": root_gid,
            "maximumCapturedBytes": MAXIMUM_CAPTURED_OUTPUT_BYTES,
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    script = _NODE_PROGRAM_TEMPLATE.replace("__AML_CONFIGURATION__", configuration)
    return ContainerCredentialStoreProgram(
        script=script,
        agent_uid=agent_uid,
        root_uid=root_uid,
    )


_NODE_PROGRAM_TEMPLATE = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const configuration = __AML_CONFIGURATION__;

function resolved(absolutePath) {
  if (!absolutePath.startsWith('/')) throw new Error('fixed path required');
  return configuration.rootPrefix + absolutePath;
}

const credentialRoot = resolved('/credential-store');
const codexHome = resolved('/credential-store/.codex');
const generations = resolved('/credential-store/.aml-auth-generations');
const authPath = resolved('/credential-store/.codex/auth.json');
const expiredTemporaryPath = resolved('/credential-store/.codex/.auth.json.aml-expired.tmp');
const outsideRoots = [
  ['/home/agent', resolved('/home/agent')],
  ['/workspace', resolved('/workspace')],
  ['/tmp', resolved('/tmp')],
];
const maximumAuthBytes = 1024 * 1024;
const maximumCapturedBytes = configuration.maximumCapturedBytes;
const forcedExpiredAccessToken = 'eyJhbGciOiJub25lIn0.eyJleHAiOjF9.';
const forcedExpiredLastRefresh = '1970-01-01T00:00:00Z';

function modeOf(stat) { return stat.mode & 0o777; }
function requireEffectiveUid(expected) {
  if (typeof process.getuid !== 'function' || process.getuid() !== expected) throw new Error();
}
function requireDirectoryMetadata(target, uid, mode) {
  const value = fs.lstatSync(target);
  if (!value.isDirectory() || value.isSymbolicLink() || value.uid !== uid ||
      modeOf(value) !== mode) {
    throw new Error();
  }
  return value;
}
function requireDirectory(target, uid, mode) {
  const before = requireDirectoryMetadata(target, uid, mode);
  const descriptor = fs.openSync(
    target,
    fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | fs.constants.O_NOFOLLOW,
  );
  try {
    const opened = fs.fstatSync(descriptor);
    const after = fs.lstatSync(target);
    if (!opened.isDirectory() || !after.isDirectory() || opened.uid !== uid ||
        after.uid !== uid || modeOf(opened) !== mode || modeOf(after) !== mode ||
        !sameIdentity(before, opened) || !sameIdentity(opened, after)) {
      throw new Error();
    }
  } finally {
    fs.closeSync(descriptor);
  }
}
function sameIdentity(left, right) {
  return left.dev === right.dev && left.ino === right.ino;
}
function requireRegularFileStat(value, uid, mode) {
  if (!value.isFile() || value.isSymbolicLink() || value.uid !== uid ||
      modeOf(value) !== mode || value.nlink !== 1 || value.size < 1 ||
      value.size > maximumAuthBytes) {
    throw new Error();
  }
}
function unchangedRegularFileStat(before, after) {
  return sameIdentity(before, after) && before.mode === after.mode &&
    before.uid === after.uid && before.gid === after.gid && before.nlink === after.nlink &&
    before.size === after.size && before.mtimeMs === after.mtimeMs &&
    before.ctimeMs === after.ctimeMs;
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
        content.length !== afterDescriptor.size) {
      throw new Error();
    }
    return content;
  } finally {
    fs.closeSync(descriptor);
  }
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
function pathExists(target) {
  try {
    fs.lstatSync(target);
    return true;
  } catch (error) {
    if (error && error.code === 'ENOENT') return false;
    throw error;
  }
}
function unlinkCreatedFile(target, identity) {
  if (identity === null) return;
  try {
    const current = fs.lstatSync(target);
    if (sameIdentity(current, identity) && current.isFile() && !current.isSymbolicLink()) {
      fs.unlinkSync(target);
    }
  } catch (_error) {}
}
function parseAuth(content) {
  const value = JSON.parse(content.toString('utf8'));
  if (value === null || typeof value !== 'object' || Array.isArray(value)) throw new Error();
  return value;
}
function createPrivateDirectory(target, uid, gid, mode) {
  try {
    fs.mkdirSync(target, {mode});
    fs.chmodSync(target, mode);
    fs.chownSync(target, uid, gid);
  } catch (error) {
    if (!error || error.code !== 'EEXIST') throw error;
  }
  requireDirectory(target, uid, mode);
}
function requireStoreLayout() {
  requireDirectory(credentialRoot, configuration.rootUid, 0o711);
  requireDirectory(codexHome, configuration.agentUid, 0o700);
  requireDirectory(generations, configuration.rootUid, 0o700);
}
function requireAgentStoreLayout() {
  requireDirectoryMetadata(credentialRoot, configuration.rootUid, 0o711);
  requireDirectory(codexHome, configuration.agentUid, 0o700);
  requireDirectoryMetadata(generations, configuration.rootUid, 0o700);
}
function initialize() {
  requireEffectiveUid(configuration.rootUid);
  requireDirectory(credentialRoot, configuration.rootUid, 0o711);
  createPrivateDirectory(codexHome, configuration.agentUid, configuration.agentGid, 0o700);
  createPrivateDirectory(generations, configuration.rootUid, configuration.rootGid, 0o700);
  process.stdout.write(JSON.stringify({initialized: true}));
}
function authState() {
  requireEffectiveUid(configuration.rootUid);
  requireStoreLayout();
  const auth = parseAuth(readValidatedFile(authPath, configuration.agentUid, 0o600));
  const tokens = auth.tokens !== null && typeof auth.tokens === 'object' &&
    !Array.isArray(auth.tokens)
    ? auth.tokens : {};
  process.stdout.write(JSON.stringify({
    access: typeof tokens.access_token === 'string' && Buffer.byteLength(tokens.access_token) >= 16,
    refresh: typeof tokens.refresh_token === 'string' &&
      Buffer.byteLength(tokens.refresh_token) >= 16,
  }));
}
function authPrivate() {
  requireEffectiveUid(configuration.rootUid);
  requireStoreLayout();
  readValidatedFile(authPath, configuration.agentUid, 0o600);
  process.stdout.write(JSON.stringify({private: true}));
}
function authSnapshot() {
  requireEffectiveUid(configuration.rootUid);
  requireStoreLayout();
  const content = readValidatedFile(authPath, configuration.agentUid, 0o600);
  process.stdout.write(JSON.stringify({
    snapshot: crypto.createHash('sha256').update(content).digest('hex'),
  }));
}
function forcedExpiryMarkerState() {
  requireEffectiveUid(configuration.rootUid);
  requireStoreLayout();
  const auth = parseAuth(readValidatedFile(authPath, configuration.agentUid, 0o600));
  const tokens = auth.tokens !== null && typeof auth.tokens === 'object' &&
    !Array.isArray(auth.tokens) ? auth.tokens : {};
  process.stdout.write(JSON.stringify({
    forced_expiry_marker_present:
      tokens.access_token === forcedExpiredAccessToken &&
      auth.last_refresh === forcedExpiredLastRefresh,
  }));
}
function forceExpire() {
  requireEffectiveUid(configuration.agentUid);
  requireAgentStoreLayout();
  const auth = parseAuth(readValidatedFile(authPath, configuration.agentUid, 0o600));
  if (auth.tokens === null || typeof auth.tokens !== 'object' || Array.isArray(auth.tokens) ||
      typeof auth.tokens.access_token !== 'string') {
    throw new Error();
  }
  auth.tokens.access_token = forcedExpiredAccessToken;
  auth.last_refresh = forcedExpiredLastRefresh;
  const replacement = Buffer.from(JSON.stringify(auth) + '\n', 'utf8');
  if (replacement.length < 1 || replacement.length > maximumAuthBytes) throw new Error();
  requireAbsent(expiredTemporaryPath);
  let descriptor = null;
  let createdIdentity = null;
  let renamed = false;
  try {
    descriptor = fs.openSync(
      expiredTemporaryPath,
      fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | fs.constants.O_NOFOLLOW,
      0o600,
    );
    fs.fchmodSync(descriptor, 0o600);
    createdIdentity = fs.fstatSync(descriptor);
    if (!createdIdentity.isFile() || createdIdentity.uid !== configuration.agentUid ||
        modeOf(createdIdentity) !== 0o600 || createdIdentity.nlink !== 1) {
      throw new Error();
    }
    fs.writeFileSync(descriptor, replacement);
    fs.fsyncSync(descriptor);
    const written = fs.fstatSync(descriptor);
    if (!sameIdentity(createdIdentity, written) || written.size !== replacement.length) {
      throw new Error();
    }
    fs.closeSync(descriptor);
    descriptor = null;
    const named = fs.lstatSync(expiredTemporaryPath);
    requireRegularFileStat(named, configuration.agentUid, 0o600);
    if (!sameIdentity(createdIdentity, named)) throw new Error();
    fs.renameSync(expiredTemporaryPath, authPath);
    renamed = true;
    readValidatedFile(authPath, configuration.agentUid, 0o600);
  } finally {
    if (descriptor !== null) {
      try { fs.closeSync(descriptor); } catch (_error) {}
    }
    if (!renamed) unlinkCreatedFile(expiredTemporaryPath, createdIdentity);
  }
}
function snapshotGeneration(attemptId) {
  requireEffectiveUid(configuration.rootUid);
  if (!/^attempt-[1-9][0-9]*$/.test(attemptId)) throw new Error();
  requireStoreLayout();
  const content = readValidatedFile(authPath, configuration.agentUid, 0o600);
  parseAuth(content);
  const target = path.join(generations, attemptId + '.auth.json');
  requireAbsent(target);
  let descriptor = null;
  let createdIdentity = null;
  let completed = false;
  try {
    descriptor = fs.openSync(
      target,
      fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | fs.constants.O_NOFOLLOW,
      0o400,
    );
    fs.fchmodSync(descriptor, 0o400);
    createdIdentity = fs.fstatSync(descriptor);
    if (!createdIdentity.isFile() || createdIdentity.uid !== configuration.rootUid ||
        modeOf(createdIdentity) !== 0o400 || createdIdentity.nlink !== 1) {
      throw new Error();
    }
    fs.writeFileSync(descriptor, content);
    fs.fsyncSync(descriptor);
    const written = fs.fstatSync(descriptor);
    if (!sameIdentity(createdIdentity, written) || written.size !== content.length) {
      throw new Error();
    }
    fs.closeSync(descriptor);
    descriptor = null;
    const named = fs.lstatSync(target);
    requireRegularFileStat(named, configuration.rootUid, 0o400);
    if (!sameIdentity(createdIdentity, named)) throw new Error();
    completed = true;
  } finally {
    if (descriptor !== null) {
      try { fs.closeSync(descriptor); } catch (_error) {}
    }
    if (!completed) unlinkCreatedFile(target, createdIdentity);
  }
}
function addSensitiveString(value, strings) {
  if (typeof value === 'string' && Buffer.byteLength(value, 'utf8') >= 16) strings.add(value);
}
function addCredentialStrings(auth, strings) {
  addSensitiveString(auth.OPENAI_API_KEY, strings);
  const tokens = auth.tokens;
  if (tokens === null || typeof tokens !== 'object' || Array.isArray(tokens)) return;
  for (const name of ['access_token', 'id_token', 'account_id', 'refresh_token']) {
    addSensitiveString(tokens[name], strings);
  }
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
function readBoundedStandardInput(maximumBytes) {
  const chunks = [];
  const buffer = Buffer.alloc(64 * 1024);
  let total = 0;
  while (true) {
    const bytesUntilRejection = maximumBytes + 1 - total;
    const count = fs.readSync(
      0,
      buffer,
      0,
      Math.min(buffer.length, bytesUntilRejection),
      null,
    );
    if (count === 0) return Buffer.concat(chunks, total);
    total += count;
    if (total > maximumBytes) throw new Error();
    chunks.push(Buffer.from(buffer.subarray(0, count)));
  }
}
function scanCapturedOutput(authDocuments) {
  if (!Array.isArray(authDocuments) || authDocuments.length === 0) throw new Error();
  const sensitiveStrings = new Set();
  for (const document of authDocuments) addCredentialStrings(document, sensitiveStrings);
  if (sensitiveStrings.size === 0) throw new Error();
  const captured = readBoundedStandardInput(maximumCapturedBytes);
  let exposed = false;
  for (const value of sensitiveStrings) {
    for (const encoding of sensitiveEncodings(value)) {
      if (encoding.length > 0 && captured.includes(encoding)) exposed = true;
    }
  }
  process.stdout.write(JSON.stringify({secret_exposure_detected: exposed}));
}
function scanBootstrapOutput() {
  requireEffectiveUid(configuration.rootUid);
  requireStoreLayout();
  if (!pathExists(authPath)) {
    // A user may leave the isolated device flow before Codex creates auth.json.
    // The provider has already been stopped and drained before this scanner runs,
    // so a stable absence proves that no newly persisted credential exists to
    // match.  Still consume the complete bounded capture and recheck absence so
    // this path cannot bypass the output limit or a concurrent file appearance.
    requireAbsent(authPath);
    readBoundedStandardInput(maximumCapturedBytes);
    requireAbsent(authPath);
    process.stdout.write(JSON.stringify({secret_exposure_detected: false}));
    return;
  }
  // Bootstrap precedes every Attempt snapshot, so current auth is the complete
  // credential set for this phase; matching itself is shared below. Running this
  // scanner as the trusted supervisor uid prevents the provider from tampering
  // with the scanner process or its Docker seam.
  scanCapturedOutput([
    parseAuth(readValidatedFile(authPath, configuration.agentUid, 0o600)),
  ]);
}
function scanOutput() {
  requireEffectiveUid(configuration.rootUid);
  requireStoreLayout();
  const authDocuments = [parseAuth(readValidatedFile(
    authPath, configuration.agentUid, 0o600,
  ))];
  const entries = fs.readdirSync(generations).sort();
  for (const entry of entries) {
    if (!/^attempt-[1-9][0-9]*\.auth\.json$/.test(entry)) throw new Error();
    authDocuments.push(parseAuth(readValidatedFile(
      path.join(generations, entry),
      configuration.rootUid,
      0o400,
    )));
  }
  scanCapturedOutput(authDocuments);
}
function updateDigestField(digest, value) {
  const bytes = Buffer.isBuffer(value) ? value : Buffer.from(String(value), 'utf8');
  const size = Buffer.alloc(8);
  size.writeBigUInt64BE(BigInt(bytes.length));
  digest.update(size);
  digest.update(bytes);
}
function unchangedStat(before, after) {
  return sameIdentity(before, after) && before.mode === after.mode && before.uid === after.uid &&
    before.gid === after.gid && before.size === after.size && before.mtimeMs === after.mtimeMs &&
    before.ctimeMs === after.ctimeMs;
}
function hashOutsideEntry(digest, target, logicalPath) {
  const before = fs.lstatSync(target);
  if (before.isSymbolicLink()) throw new Error();
  if (before.isDirectory()) {
    const descriptor = fs.openSync(
      target,
      fs.constants.O_RDONLY | fs.constants.O_DIRECTORY | fs.constants.O_NOFOLLOW,
    );
    try {
      const opened = fs.fstatSync(descriptor);
      if (!opened.isDirectory() || !sameIdentity(before, opened)) throw new Error();
      updateDigestField(digest, 'directory');
      updateDigestField(digest, logicalPath);
      updateDigestField(digest, JSON.stringify({
        dev: before.dev, ino: before.ino, mode: before.mode, uid: before.uid, gid: before.gid,
        mtimeMs: before.mtimeMs, ctimeMs: before.ctimeMs,
      }));
      const entries = fs.readdirSync(target).sort();
      for (const entry of entries) {
        if (entry === '.' || entry === '..' || entry.includes('\0')) throw new Error();
        hashOutsideEntry(digest, path.join(target, entry), logicalPath + '/' + entry);
      }
      const afterDescriptor = fs.fstatSync(descriptor);
      const afterPath = fs.lstatSync(target);
      if (!afterDescriptor.isDirectory() || !afterPath.isDirectory() ||
          !unchangedStat(opened, afterDescriptor) || !unchangedStat(opened, afterPath)) {
        throw new Error();
      }
    } finally {
      fs.closeSync(descriptor);
    }
    return;
  }
  if (!before.isFile()) throw new Error();
  const descriptor = fs.openSync(target, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW);
  try {
    const opened = fs.fstatSync(descriptor);
    if (!opened.isFile() || !sameIdentity(before, opened)) throw new Error();
    updateDigestField(digest, 'file');
    updateDigestField(digest, logicalPath);
    updateDigestField(digest, JSON.stringify({
      dev: before.dev, ino: before.ino, mode: before.mode, uid: before.uid, gid: before.gid,
      size: before.size, mtimeMs: before.mtimeMs, ctimeMs: before.ctimeMs,
    }));
    const buffer = Buffer.alloc(64 * 1024);
    let total = 0;
    while (true) {
      const count = fs.readSync(descriptor, buffer, 0, buffer.length, null);
      if (count === 0) break;
      digest.update(buffer.subarray(0, count));
      total += count;
    }
    const afterDescriptor = fs.fstatSync(descriptor);
    const afterPath = fs.lstatSync(target);
    if (!afterDescriptor.isFile() || !afterPath.isFile() || total !== opened.size ||
        !unchangedStat(opened, afterDescriptor) || !unchangedStat(opened, afterPath)) {
      throw new Error();
    }
  } finally {
    fs.closeSync(descriptor);
  }
}
function outsideSnapshot() {
  requireEffectiveUid(configuration.rootUid);
  requireStoreLayout();
  const digest = crypto.createHash('sha256');
  for (const [logicalPath, target] of outsideRoots) {
    hashOutsideEntry(digest, target, logicalPath);
  }
  process.stdout.write(JSON.stringify({snapshot: digest.digest('hex')}));
}

try {
  const action = process.argv[1];
  if (action === 'initialize' && process.argv.length === 2) initialize();
  else if (action === 'auth-state' && process.argv.length === 2) authState();
  else if (action === 'auth-private' && process.argv.length === 2) authPrivate();
  else if (action === 'auth-snapshot' && process.argv.length === 2) authSnapshot();
  else if (action === 'forced-expiry-marker-state' && process.argv.length === 2) {
    forcedExpiryMarkerState();
  }
  else if (action === 'force-expire' && process.argv.length === 2) forceExpire();
  else if (action === 'snapshot-generation' && process.argv.length === 3) {
    snapshotGeneration(process.argv[2]);
  }
  else if (action === 'scan-bootstrap-output' && process.argv.length === 2) {
    scanBootstrapOutput();
  }
  else if (action === 'scan-output' && process.argv.length === 2) scanOutput();
  else if (action === 'outside-snapshot' && process.argv.length === 2) outsideSnapshot();
  else throw new Error();
} catch (_error) {
  process.exitCode = 2;
}
"""


PRODUCTION_CONTAINER_CREDENTIAL_STORE = _build_program(
    root_prefix="",
    agent_uid=10001,
    agent_gid=10001,
    root_uid=0,
    root_gid=0,
)
