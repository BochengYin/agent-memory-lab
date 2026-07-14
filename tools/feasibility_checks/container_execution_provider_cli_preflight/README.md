# Pinned provider CLI preflight

This disposable check validates the credential-free part of the Step 6 provider
surface in the pinned Linux image:

- Claude Code reports `2.1.185`.
- Codex CLI reports `0.144.1`.
- Codex reports `hooks stable true` from `codex features list`.
- Claude's hidden `--init-only` path fires a synthetic `SessionStart(startup)`
  hook without sending a prompt or requesting a model turn.

The check configures a read-only root, three disposable tmpfs paths, no mounts,
`--network none`, no Linux capabilities, no persisted Docker logs, a 512 MiB
memory limit, one CPU, and a 128-process limit. The probe runs behind a
container-local 25-second hard timeout, independently of the Docker client's
30-second timeout. The fixed schema labels these as configured controls rather
than independently observed network facts. The Docker client itself receives a
temporary `HOME` and `DOCKER_CONFIG`, so this check does not load host Docker
credentials. No provider credential file or provider secret environment
variable is passed. The check never runs `login`, `claude -p`, or `codex exec`.

## Prerequisite

Build the local image described by
`../container_execution_provider_cli_image/README.md`. The check uses
`--pull never`; a missing image is a fixed-schema `blocked` result, never a
network pull.

## Run

From the repository root:

```bash
python3 tools/feasibility_checks/container_execution_provider_cli_preflight/check.py
```

Only one JSON object using schema
`agent-memory-lab.provider-cli-preflight/v1` is written to stdout. Provider CLI
stdout/stderr is parsed in memory and is neither printed nor sent to
`RunRecorder`. The named container is force-removed in `finally`, including on
timeout and parser failure; a generic Docker inspection error is not accepted
as proof that the container is absent. The result also records the resolved
Linux platform and local image content ID. The container is started by that
inspected content ID rather than by the mutable local tag, so the recorded image
and executed image are the same local object.

This result is not evidence for OAuth login, session continuation, token
refresh, gateway routing, `UserPromptSubmit`/`Stop` cadence, or exact Codex hook
hash trust. It also does not pin the mutable local tag to an approved
distribution digest. Those remain separate feasibility gates.
