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
Its root-owned configurations and handlers are immutable to that process; the
expected SHA-256 digest of every synthetic asset is checked before and after
all three provider invocations. Two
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

The companion offline check uses the real production
`SelfImprovementLoopMemory` contribution and the real Claude/Codex renderers.
It executes the three transformed, pinned handlers with synthetic payloads and
freezes their exact configuration hashes, handler hashes, native
event/matcher/timeout mapping, context output, non-error silence, and
deterministic read-only behavior when the same payload is replayed:

```bash
uv run python tools/feasibility_checks/container_execution_hook_init_only/offline_contract.py
```

`live_runner_contract.py` is deliberately non-executable. Its v12 contract is
the immutable input for a separately authorized live provider session:
bounded turn counts, no host mounts, declared gateways only, handler
network/model denial, sanitized evidence only, no hook-trust bypass, exact
cadence capture, four event-specific context effects, Stop blocking, and
repeated-dispatch effect capture.

H2 v12 keeps the three formal SelfImprovementLoop handler hashes and both formal
provider configuration hashes unchanged. One feasibility-only executable at
`probe_assets/hook_probe.py` is registered for the four context-effect events
`SessionStart`, `UserPromptSubmit`, `PostToolUse(Bash)`, and `Stop`. Claude also
registers the same executable for cadence-only `SessionEnd`; that path is
silent, does not read or emit the nonce, and does not touch Stop state. Pinned
Codex 0.144.1 exposes only the four official native events, so every Codex
strategy record carries the hash-bound `native_event_unavailable` capability
finding. Its independently observed CLI process/session close is lifecycle
evidence, not native `SessionEnd` cadence. A mechanism that declares a native
`SessionEnd` dependency therefore still fails closed on Codex.

The handler accepts at most 64 KiB of strict, duplicate-key-free JSON. Its
random base nonce exists only at
`/run/agent-memory-lab/hook-dispatch/context-nonce` in a sidecar-private nested
tmpfs, as root:root mode 0600, created with `O_EXCL|O_NOFOLLOW` and both file and
parent-directory fsync. It derives four event-specific markers; retained
evidence contains only their SHA-256 digests and four separate observed bits.
Each strategy also resets and destroys its private Stop marker. No aggregate
"nonce observed" bit is accepted.

Before Docker, OAuth, or a model gateway can start, the composition
byte-validates exactly one executable and these pins:

- probe handler: `b85f26c1c7cc443db0b3a37c90a4dc3e9c0c7e675d34bae3e658daf86f27c208`;
- Claude probe config (five registrations): `b9b29ea8f94abc9792ce2770ae435464aef6b3c56e945c07ba36f84bd13af956`;
- Codex probe config (four registrations): `2ec2b50b517136d7ab5d2b02fa36beb2ee54784e03c2dba3428c4c71eb8c832d`.

Both probe hashes and the SessionEnd capability/lifecycle fields are covered by
each strategy's canonical evidence hash and transitively by the provider
cadence/effect digest. The v12 canonical live contract SHA-256 is
`1882cbbe92c86c47c2a91780c95596257fd7cac45e5e357d638f68d42ba84773`.
The production gateway sidecar program SHA-256 is
`c9eb2ab637d8c06359aa66a66093e76277a95714be9bc85342278af61e53e933`.
The strict transport schemas are sanitized capture v8, live result v10,
provider evidence v8, project OAuth provider lifecycle v1, and gateway model
runtime observation v3. A request rejected locally for an exact model-runtime
envelope mismatch records `model_runtime_mismatch`, performs no provider write,
and seals exact zero usage without poisoning provider model observation. A
provider response or response-body ambiguity still poisons that observation and
fails closed. Claude response-event and usage-line observation retain the 4 MiB
bound. Codex uses bounded-state selective JSON validation with maximum nesting
256, selected strings 4096 bytes, and number tokens 128 bytes; irrelevant large
fields are never accumulated or persisted. Streaming UTF-8 is fatal, selected paths
use JSON-stringified component arrays, only JSON's four whitespace code points are
accepted, and malformed events fail closed.

The explicit Codex enrollment relay keeps provider RPC and raw process streams
inside the disposable Agent container. Its dedicated fixed envelope carries
only the canonical verification URL plus repr-hidden `loginId` and `userCode`;
both transients enter the rejecting registry before user-code presentation.
Credential-container removal and bootstrap close share one parent absolute
cleanup deadline, while the bootstrap close retains its independent policy
ceiling. A partial close is recorded once and is never retried.

The exact Claude runtime is requested model `claude-sonnet-4-5`, resolved model
`claude-sonnet-4-5-20250929`, `max_tokens=32000`, and
`thinking.budget_tokens=31999`; the `thinking` object has exactly
`budget_tokens` and `type=enabled`. The exact Codex runtime is requested and
resolved model `gpt-5.6-sol`, provider `aml_local`,
`parallel_tool_calls=false`, `reasoning.effort=high`, and
`text.verbosity=low`. Every other member of the closed inference-parameter
vocabulary must be absent unless declared. The gateway forwards only
`JSON.stringify` of the validated parsed envelope, uses that normalized
buffer's byte length for `Content-Length`, and never forwards the original raw
request bytes.

Each Claude strategy now proves five sequential inference `POST` requests, so
its authoritative model counts are received/provider/denied `5/5/0`, with no
denial category and five zero local-catalog prefixes. Codex answers the exact local
catalog target `/backend-api/codex/models?client_version=0.144.1` with 404 and
never forwards it. CLI resume observes catalog requests `2,0,0,3,0` before
its five inference requests and counts `10/5/5`; the long-lived app-server
strategy observes `2,0,0,1,0` and counts `8/5/3`. Each provider scenario has
one 300-second absolute provider deadline; the acknowledged H2 run allows at
most 16 model turns in total and at most five per strategy.

The request-bound parser still holds the current nonce plan and therefore
checks every marker digest against that exact nonce before raw capture is
released. The installed parser later checks strict schema, immutable pins, and
canonical record integrity; it cannot and does not claim to re-derive dynamic
markers from an erased nonce. Formal consumers bind the installed parser's
canonical result/provider digests as runtime-lock evidence.

The credential-free nested-mount check proves the sidecar can see its private
nonce while both the Agent uid and a root probe of the parent socket volume
cannot, then unlinks and fsyncs the private state:

```bash
uv run python tools/feasibility_checks/container_execution_hook_init_only/private_state_mount_check.py
```

The exact acknowledged entrypoint remains:

```bash
PYTHONDONTWRITEBYTECODE=1 UV_CACHE_DIR=/tmp/uv-cache uv run python tools/feasibility_checks/container_execution_hook_init_only/live_runner.py \
  --acknowledge-real-claude-and-codex-native-hooks-and-up-to-sixteen-model-turns \
  --project-oauth-helper-executable /absolute/path/to/agent-memory-lab-oauth-keychain \
  --project-oauth-helper-content-sha256 <lowercase-sha256> \
  --project-oauth-lock-root /absolute/path/to/project-oauth-locks
```

The seven arguments are exact and ordered. The three project-source values are
non-secret pins; the runner does not consult environment variables or default
host paths. They build the canonical
`ProjectOAuthSourceRuntimeConfiguration`, whose commitment is retained in each
provider lifecycle and cross-checked by the runtime-lock builder.

The concrete provider command/sanitization/close-barrier adapters bind the
v12 live runner to `DockerPrivateHookProbeStateLifecycle`. The
credential-free mount command executes that same module against a real
sidecar nested tmpfs and the Agent's read-only parent-volume view, including
`st_nlink == 1`, Stop reset/destruction, fsync, absence, and cleanup proofs.
This remains substrate evidence, not provider-native live evidence.

After the exact acknowledgement, the default Claude/Codex drivers lazily create
a disposable production topology: the exact locked Agent
image, the production declared-gateway sidecar, one root/networkless hook
sidecar with nested private tmpfs, the Agent's read-only socket-volume view, and
the canonical provider hook configuration. The same
`PrivateStateBoundProductionHookRuntime` proves that mount boundary before the
runtime checks the model/OAuth aliases and denied control/general-network
routes. Construction and import remain side-effect free, and cleanup proves the
containers, gateway deployment, networks, and volumes absent.

The v12 evidence schema admits the exact project-source facts and lifecycle:
READY preflight, immediate registered initial writeback, one registered durable
writeback after process stop and before seal for each exact strategy, and final
READY release only after materialization destruction. Each provider lifecycle
is bound to `h2-{provider}-hook-probe` and the two exact strategy Attempt ids.
It has its own canonical commitment, which is transitively bound into the provider
cadence/effect digest. No ambient
provider credential source is read, the approved project source is read but is
never mounted into the container, the project source remains persisted outside
run artifacts, and raw credential values are absent from retained run
artifacts. The production H2 bootstrap projects those facts from actual
project-source materialization evidence rather than an interactive bootstrap
or constants. The current acknowledged run completed that gate without opening
provider OAuth UI.

The fixed `agent-memory-lab.hook-init-only/v2` result explicitly reports the
turn-bearing boundaries that this check cannot cross. The unresolved machine
gates cover:

- Claude `SessionStart`/`SessionEnd` cadence under both a long-lived process
  and per-Attempt CLI resume;
- `UserPromptSubmit` and `Stop` cadence per Attempt/turn and the real `Stop`
  block effect;
- Claude `PostToolUse`'s provider-delivered payload and injected-context effect;
- Codex activation/payload and cadence under both implementation strategies,
  project trust, and exact hook-hash trust; and
- actual provider cadence and the effect of repeated provider deliveries. The
  harness intentionally does not claim provider-level exactly-once delivery.

The pinned SelfImprovementLoop mappings and handler I/O are now proven without
credentials. Provider delivery and actual model-context visibility remain live
session questions; the offline result does not relabel them as runtime proof.

## Resolved substrate and passing current OAuth/H2 live evidence

Frozen v8.1 now resolves the missing-native-id case with the harness-owned hook
dispatch relay. Each provider delivery receives a new, non-reusable
`hook_dispatch_id`; before the handler runs, an append-only ledger fsyncs that
id together with CodingTask, provider session, event identity, and sequence.
Only a transport retry carrying the same `hook_dispatch_id` reuses the cached
result. Two different deliveries with identical payload hashes remain two
dispatches. The credential-free v2 offline contract executes this path and
proves both behaviors.

The relay contract pins bounded strict-JSON stdin, bounded stdout/stderr,
fixed-argv local handlers, no hook-handler network or model access, and a
ledger/descriptor root outside candidate-visible mounts. Current
SelfImprovementLoop handlers explicitly declare
`context_only_read_only`. A future MemoryState- or workspace-mutating handler
without a provider native event id fails during rendering.

The retained D90 Claude v5 and Codex v3 READY-reuse envelopes passed, and the
D90 H2 v12 result supplied the pinned cadence and repeated-dispatch-effect evidence
required for both provider CLI contracts at its historical gateway-program
commitment. The production image
and runtime composition now install the exact relay profile at
`/opt/agent-memory-lab/bin/hook-dispatch-relay`, prove its private ledger is not
mounted into the candidate namespace, and are locally pinned to Agent image
`sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`,
whose exact derivative parent is
`sha256:962fd586896fcc75292619fa8df07e1bca3c25944547a3722103e99f5e23f9dd`
and whose parent provenance is
`sha256:5bd4388e26bf2f11f4c3815ea52ca22c97010de04a7f49998a3fb683637a8e65`,
and evaluator image
`sha256:9ad3bb0e7fbb290c64f7a84a14f918f2155166200e4fb8941405ed34fdc08b10`.
The current H2 semantic contract SHA-256 is
`1882cbbe92c86c47c2a91780c95596257fd7cac45e5e357d638f68d42ba84773`;
the historical D90 passing H2 live result SHA-256 is
`7dfa26f42ae52eae0b63536d5a8bb05796ed518d512f34378ff85e7c8c9af1f2`.
The two D90 runtime-lock builds were byte-identical with SHA-256
`e9cafe6d27437d011e22cc3e2f1ee77019feddb3436caf064bf98a6525529bb4`;
the two resulting production-bound manifests were byte-identical with SHA-256
`3d854dc05b8e1c9b10e042e09aa6cccb106dd8fbcc6a4f958d53050af3b595d6`.
That digest was exactly authorized and executed once as D92. It stopped safely
during the twenty-first run's reached position 7 `usage_sealed` close; no audit,
summary, score, or report was produced. The repaired sidecar source SHA-256 is
`c9eb2ab637d8c06359aa66a66093e76277a95714be9bc85342278af61e53e933`.
The source and contract change made D90 H2, its runtime lock, and the D91/D92
manifest historical evidence only and opened the replacement gates at that time. D96
later retained passing current H2 evidence, byte-identical runtime locks, and exact
manifest `3dd8c85b547ac15f544fa095f3959bfe55f9ef2bdd3d2ae6954eae8efbf18a20`.
That manifest's later partial execution produced no score, and its authorization is
consumed. New formal benchmark execution manifests bind provider-isolated Claude/Codex
FIFO lanes, global `FailedAt` pause, neutral peer close, partial status, and exact
manifest/status/records/suffix-bound resume; resume always requires fresh exact
authorization. This hook check does not authorize a provider-backed run. The historical D78 manifest
`05e8da70bf7b86cd38eda6ce8b247713592bb4137093bcd742d05e451db5c22f`
was exactly authorized for D79 formal benchmark execution, which completed all six scheduled
runs with sealed source commitments, `Scored` dispositions, `clean` audits, and no
infrastructure-invalid, benchmark-invalid, or contaminated outcome. Codex completed
4/4 positions on all three variants; Claude completed prefix 2 on all three and then
exhausted position 3's 10-Attempt policy. The canonical score/report JSON SHA-256 is
`e89d547a5fd4e5b82242a99c27441787b80561ff0cb98a8b9b0a77bd4a78b97c`,
the Markdown report SHA-256 is
`4b86f3e4954a9cb30d78a7958a4bfced8735482ac2e60686399c10dd28f4e307`,
and post-run checks found no `aml-*` container, network, or volume. The historical D75
digest `cdc396845899af8f6734c3764e8658e46fbd6d8f51f7fe4536e5c9f39950bc66`
was authorized and formal benchmark execution safely stopped after the second scheduled
run reached a task-position-4 `RunAbort`: its close prefix completed through
`before_usage_seal_completed`, but `usage_sealed` failed closed. The first run's
sealed journal SHA-256 is
`48746d9301c5be8561a775476ebb6033834fd33afb78bc4aef86167cabd0bac9`;
the aborted second run's sealed journal SHA-256 is
`ad34ced24ff8d0dbb114d7c032d07c87be065c0af11b42cd467107039de6ca87`.
No experiment audit, summary, score, or report was produced, and no `aml-*` Docker
resource remained.
The D71 runtime lock and its H2 result remain immutable historical evidence.

The exit-2 evidence here is only a credential-free `SessionStart` dispatch; it
does not prove `Stop` blocking. Passing both credential-free checks therefore
means only that the init-only and offline-contract slices passed; it is not full
F0 hook evidence.
