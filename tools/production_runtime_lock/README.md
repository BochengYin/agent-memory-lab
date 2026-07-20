# Production runtime-lock builder

This local-only command builds one deterministic core-v1 batch-1 runtime lock
from already-retained, sanitized evidence:

```bash
uv run python -m tools.production_runtime_lock.build \
  --claude-declared-gateway-result /absolute/path/claude-ready-reuse.json \
  --codex-declared-gateway-result /absolute/path/codex-ready-reuse.json \
  --provider-hook-live-result /absolute/path/provider-hook-live.json \
  --production-image-admission-result /absolute/path/production-image-admission.json \
  --production-image-lock /absolute/path/production-image.lock.json \
  --agent-image-admission-manifest /absolute/path/agent-image-admission.json \
  --evaluator-image-admission-manifest /absolute/path/evaluator-image-admission.json \
  --project-oauth-helper-executable /absolute/path/agent-memory-lab-oauth-keychain \
  --project-oauth-helper-content-sha256 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef \
  --project-oauth-lock-root /absolute/path/oauth-locks \
  --output /absolute/path/new-runtime-lock.json
```

The output path must be absolute and must not exist. Its immediate parent must
already exist, be owned by the current user, be a real directory rather than a
symlink, and not be writable by group or other users.

The command creates the lock with mode `0600` using exclusive, no-follow
creation. It completes all writes, fsyncs and closes the file, then fsyncs and
closes the parent directory. A failed commit removes only the inode created by
this invocation; it never replaces an existing path or removes a replacement
inode.

Success emits one canonical, secret-free JSON line containing only the output
path, runtime-lock SHA-256, schema version, and status. A typed evidence failure
emits only its stable gate and evidence IDs. Other failures emit only the fixed
`runtime_lock_build_failed` gate.

This builder does not enroll OAuth, read provider credentials, invoke a model,
run live gates, or start a formal benchmark.
