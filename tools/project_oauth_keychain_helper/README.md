# Agent Memory Lab project OAuth Keychain helper

This helper is deliberately not a general-purpose secret-store client. It accepts only three
operations (`read`, `create`, and atomic `replace`) and exactly two Agent Memory Lab-owned
service/account pairs.

Secret item bytes are accepted only on bounded stdin and returned only on bounded stdout. Service
and account identifiers are non-secret fixed argv. The helper never reads Claude Code or Codex
vendor Keychain items and never emits diagnostic text.

The admitted production binary must be built into an existing owner-only (`0700`) directory:

```bash
python tools/project_oauth_keychain_helper/build.py \
  --output /absolute/private/bin/agent-memory-lab-oauth-keychain
```

The builder compiles `main.swift`, atomically installs an owner-only `0500` binary, and prints its
SHA-256 in a canonical secret-free JSON receipt. The runtime requires that exact SHA-256 and
revalidates regular-file type, owner, mode, link count, opened inode, size, timestamps, and content
before opening a provider transaction and before every helper call. Compiling the source does not
access Keychain; executing the binary does.
