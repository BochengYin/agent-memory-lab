# Credential-free hook init-only check

This disposable Step 6 check exercises the hook surface that can be proven
without credentials, provider network access, or a model turn in the locally
cached provider image. It verifies the pinned Claude/Codex CLI versions, the
stable Codex `hooks` feature, and Claude's real `--init-only` `SessionStart`
activation path.

The synthetic Claude registration also carries `UserPromptSubmit` and
`PostToolUse(Bash)` entries. The check verifies their exact native shape and
validates the real `SessionStart` payload field contract. The observed handler
runs as uid/gid 10001 with no effective capabilities or provider credentials.
Its root-owned configuration and handler are immutable to that process; the
handler's expected SHA-256 digest is checked before and after activation. Two
more init-only invocations prove the configured one-second timeout terminates a
slow handler and that an exit-2 handler is dispatched. All three invocations
must also return the observed Claude `--init-only` success status (exit zero).
The side-effect checks are gated on that status, so a handler-created evidence
file cannot hide a later CLI failure.

The container uses `--pull never`, `--network none`, a read-only root, no host
mounts, no Docker logs, bounded tmpfs filesystems, resource limits, and an
independent 30-second hard timeout. A root bootstrap has only `SETUID` and
`SETGID`; it creates root-owned synthetic assets and then runs every provider
command through `setpriv` as uid/gid 10001. The Docker client receives a fresh
temporary `HOME` and `DOCKER_CONFIG`, and raw provider output is never emitted.

Run from the repository root after building the local image documented in
`../container_execution_provider_cli_image/README.md`:

```bash
python3 tools/feasibility_checks/container_execution_hook_init_only/check.py
```

The fixed `agent-memory-lab.hook-init-only/v1` result explicitly reports the
turn-bearing boundaries that this check cannot cross. The unresolved machine
gates cover:

- Claude `SessionStart`/`SessionEnd` cadence under both a long-lived process
  and per-Attempt CLI resume;
- `UserPromptSubmit` and `Stop` cadence per Attempt/turn, the real `Stop`
  exit-2 block effect, and duplicate-event handler idempotency;
- Claude `PostToolUse`'s actual payload and injected context;
- Codex activation/payload and cadence under both implementation strategies,
  project trust, and exact hook-hash trust; and
- the pinned SelfImprovementLoop mappings and actual payload/context for
  `SessionStart -> pre-flight.sh`, `UserPromptSubmit -> activator.sh`, and
  `PostToolUse(Bash) -> error-detector.sh`.

The exit-2 evidence here is only a credential-free `SessionStart` dispatch; it
does not prove `Stop` blocking. A `passed` result therefore means only that the
init-only slice passed; it is not full F0 hook evidence.
