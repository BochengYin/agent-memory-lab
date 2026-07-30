# Container execution feasibility checks

These checks are disposable experiments. Production modules must not import them.
Credential-free checks use only synthetic data and locally cached tools. A
credential-bearing check is listed separately, requires explicit authorization,
and must return only fixed-schema sanitized evidence.

## Runnable without credentials

| Check | Question answered |
| --- | --- |
| `container_execution_safety_skeleton` | Can a task container use tmpfs HOME, no recorder/credential mounts, no network, and leave no container behind? |
| `container_execution_agent_phase_lease` | Can every exit path use one close barrier, with a close clock independent from the Agent clock? |
| `container_execution_attempt_grant_stream` | Can REVOKING reject new requests, drain/cancel in-flight streams, and retain late usage on the old Attempt? |
| `container_execution_gateway_only_topology` | Can real internal networks enforce separately declared fake auth/model gateway routes while independent Attempt grants revoke and drain real streams? |
| `container_execution_hook_init_only` | Can the pinned Claude CLI activate immutable local hook assets without a turn, and do the production SelfImprovementLoop handlers/renderers match their exact offline contract? |
| `container_execution_readonly_finalization` | Can finalization keep candidate code read-only, memory state writable, networking denied, and model usage at zero? |
| `container_execution_provider_cli_preflight` | Does the pinned Linux image expose the expected Claude/Codex versions, Codex stable hooks, and Claude's credential-free init-only SessionStart seam? |
| `host_process_hard_deadline` | Can a separate OS-process supervisor kill and reap host adapter code that catches `BaseException` forever? |
| `oauth_container_capability_proof` | Do the exact five root-only credential-store capabilities leave Agent/provider uid 10001 with empty permitted/effective sets in the current production image? |

Run all currently authorized checks from the repository root:

```bash
python3 tools/feasibility_checks/container_execution_safety_skeleton/check.py
python3 tools/feasibility_checks/container_execution_agent_phase_lease/check.py
python3 tools/feasibility_checks/container_execution_attempt_grant_stream/check.py
python3 tools/feasibility_checks/container_execution_gateway_only_topology/check.py
python3 tools/feasibility_checks/container_execution_hook_init_only/check.py
uv run python tools/feasibility_checks/container_execution_hook_init_only/offline_contract.py
python3 tools/feasibility_checks/container_execution_readonly_finalization/check.py
python3 tools/feasibility_checks/container_execution_provider_cli_preflight/check.py
python3 tools/feasibility_checks/host_process_hard_deadline/check.py
uv run python -m tools.feasibility_checks.oauth_container_capability_proof.check
```

Docker-backed checks require a running daemon and never pull an image. The
safety skeleton, gateway-only fake-upstream topology, and read-only
finalization checks use a locally cached `python:3.11-alpine` image. Both the
provider CLI preflight and the hook init-only check instead require the
separately built provider image documented in
`container_execution_provider_cli_image/README.md`; both use `--pull never`
and report the resolved Linux architecture and local content ID in their fixed
schemas. The safety skeleton and read-only finalization checks likewise resolve
their cached tag once, execute by immutable local content ID with `--pull never`,
and report that ID and platform. The capability proof resolves the current
production tag, requires its immutable content ID to equal the production
evidence pin, runs with `--network none`, and emits only fixed-schema
capability/topology facts; it does not execute a provider binary or inspect
credentials. A local tag remains a feasibility input, not the formal
per-platform production image digest.

## Explicitly acknowledged live checks

| Check | Question answered |
| --- | --- |
| `container_execution_claude_declared_gateways_refresh/ready_reuse_live_check.py` | Can current Claude v5 reuse a pre-enrolled project OAuth source, materialize only inside the disposable Linux credential store, refresh through the declared OAuth gateway, and continue two tool-free turns without login or UI? |
| `container_execution_codex_declared_gateways_refresh/ready_reuse.py` | Can current Codex v3 reuse a pre-enrolled project OAuth source, materialize only inside the disposable Linux credential store, refresh through the declared OAuth gateway, and continue two tool-free turns without device authorization or UI? |
| `project_oauth_enrollment/live_enroll.py` | Can one explicit official login create or repair the project-owned reusable Keychain source, while READY is reused without UI? |
| `container_execution_hook_init_only/live_runner.py` | Can both pinned providers reuse READY and produce the exact H2 v12 native-hook cadence/effect, project-source lifecycle, and strict gateway model-runtime evidence under both execution strategies? |

The enrollment command is the only project-source path allowed to display
official subscription OAuth UI. H2 accepts only pre-existing READY project
items plus explicit non-secret helper path/hash/lock-root pins; it never
performs implicit enrollment or reads an ambient provider credential path.
Codex enrollment confines provider RPC plus raw stdout/stderr to the disposable
Agent container and relays only one fixed prompt envelope and terminal verdict.
Its canonical `loginId` and `userCode` are both registered before user-code
presentation. Enrollment cleanup gives container removal and bootstrap close
one parent absolute deadline and never retries a partial close.
Run model-bearing checks only with explicit live authorization:

```bash
uv run python -m \
  tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_live_check \
  --acknowledge-real-claude-two-tool-free-model-turns-with-project-oauth-reuse \
  --project-oauth-helper-executable /absolute/path/to/agent-memory-lab-oauth-keychain \
  --project-oauth-helper-content-sha256 <lowercase-sha256> \
  --project-oauth-lock-root /absolute/path/to/project-oauth-locks

uv run python -m \
  tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse \
  --acknowledge-real-codex-two-tool-free-model-turns-with-project-oauth-reuse \
  --project-oauth-helper-executable /absolute/path/to/agent-memory-lab-oauth-keychain \
  --project-oauth-helper-content-sha256 <lowercase-sha256> \
  --project-oauth-lock-root /absolute/path/to/project-oauth-locks

PYTHONDONTWRITEBYTECODE=1 UV_CACHE_DIR=/tmp/uv-cache uv run python \
  tools/feasibility_checks/container_execution_hook_init_only/live_runner.py \
  --acknowledge-real-claude-and-codex-native-hooks-and-up-to-sixteen-model-turns \
  --project-oauth-helper-executable /absolute/path/to/agent-memory-lab-oauth-keychain \
  --project-oauth-helper-content-sha256 <lowercase-sha256> \
  --project-oauth-lock-root /absolute/path/to/project-oauth-locks
```

The implementation and free topology contracts are complete. D71 Claude v5 and
Codex v3 READY reuse envelopes and one complete H2 v12 sanitized live result were
sealed; the resulting runtime lock and exact formal manifest were then used by the
authorized formal benchmark execution. D72 changed the host gateway-program commitment to
close a stream-error ambiguity, and D73 made that exact digest part of the H2 v10
canonical preimage. The READY/H2/runtime-lock gates therefore require fresh no-UI
evidence before another formal benchmark execution. One-time enrollment and no-UI reuse are
documented in `project_oauth_enrollment/README.md`. Claude v4 and Codex v2 are
historical-only formats rejected by the current runtime lock; the pre-D51
live-login entrypoints are retired and cannot satisfy a current gate.

Claude v5 failure output keeps four fixed outer materialization phases. Only an
`initial_generation` failure followed by a proven bootstrap abort can include the
failure-only `claude-ready-reuse-materialization-diagnostic-v1` payload, pinned at
`754dac296a5501d5b8e8e193b5d325f6bedcb2768b7b98ecb1c2abd72cecf5a9`.
The nested payload is limited to one closed internal phase, three request counts,
and seven booleans. It contains no credential values, scope names, provider
stdout/stderr, or raw exception text, and it does not authorize another network
route.

## Host-side deadline gate

Python-level signal interruption remains insufficient for an uncooperative
native extension or adapter code that catches `BaseException`. The
`host_process_hard_deadline` tracer now proves the reusable separate-process
boundary: deadline expiry kills the fresh process group, reaps the direct
worker, proves no group member remains executable, and fails closed with typed
evidence in less than the bounded override. Worker result IPC is size-bounded
and remains under the same absolute deadline.
On Darwin, a signal-zero process-group probe can transiently return `EPERM`
while a killed group contains only zombies or is disappearing. That result is
inconclusive, not success: the supervisor continues the exact-group `ps` state
probe under the unchanged 0.2-second probe and 1-second cleanup limits. Group
absence or all-zombie exact records prove quiescence; persistent
unobservability still fails closed.
Production OAuth adapters must execute their host-side control loop through this
boundary; the tracer alone does not claim that an adapter has been integrated.

## Resolved feasibility evidence

- Claude and Codex READY-source materialization, forced refresh, second-turn
  continuation, and terminal secret scanning completed successfully through the
  combined declared model/OAuth gateways. No host credential source was used as
  a substitute.
- Claude v5 retains the corrected confinement model introduced by historical
  v4 and separates it into three independently checked facts: exact
  noncredential-root equality only around the same-action,
  quiescent force-expiry mutation after Attempt 1 is `REVOKED` and before
  Attempt 2 is `ACTIVE`; Docker inspection of a read-only rootfs, exact declared
  writable tmpfs topology, and no host mounts; and a bounded scan of
  noncredential writable roots for then-known access/refresh secret
  encodings. Normal session/cache/workspace writes across whole Attempts are
  expected and are not credential escape. The scan does not claim coverage of
  transient, deleted, or derived encodings.
- H2 v12 pins one executable for four context-effect events and a fifth,
  cadence-only Claude `SessionEnd` registration. Codex 0.144.1's missing native
  `SessionEnd` remains an explicit hash-bound capability finding; observed Codex
  process/session close is lifecycle evidence, not native hook cadence. The
  current contract SHA-256 is
  `1882cbbe92c86c47c2a91780c95596257fd7cac45e5e357d638f68d42ba84773`;
  sanitized capture/live result/provider evidence/project OAuth lifecycle/model
  observation schemas are v8/v10/v8/v1/v3. The contract and live result both bind
  the exact production gateway sidecar source SHA-256.
  Its Codex app-server close policy also binds one closed terminal-notification
  allowlist and applies it identically to parsed pending notifications and unread
  stdout tail frames, including when a `turn/start` response arrives after them.
- Each retained project OAuth lifecycle binds the exact source-runtime profile,
  H2 CodingTask, and two strategy Attempt ids; it proves READY preflight,
  immediate initial writeback, per-Attempt writeback after process stop and
  before seal, and destruction-proven READY release. Its canonical commitment
  enters the provider cadence/effect digest and is cross-checked against the
  runtime-lock project source.
- Provider cadence/repeated-delivery effect, real `Stop` blocking, and
  provider-delivered payload/context visibility are supplied by the acknowledged
  live H2 result. The v12 request-bound parser verifies four marker digests
  against its current private nonce; the installed parser verifies strict
  schema/pins/canonical integrity without pretending it can re-derive markers
  after nonce destruction. The v2 offline hook contract proves only the harness
  fallback and deliberately makes no provider-level exactly-once claim.
- Codex project trust and exact hook-hash trust are part of the sealed live result.
  The credential-free init-only check proves Claude `SessionStart` dispatch,
  immutable assets, timeout/failure mechanics, and the local execution substrate,
  but cannot substitute for authorized provider turns.

The deterministic production images and local runtime substrate are no longer
open gates: the Agent image is
`sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`,
with exact derivative parent
`sha256:962fd586896fcc75292619fa8df07e1bca3c25944547a3722103e99f5e23f9dd`
and that parent's exact provenance
`sha256:5bd4388e26bf2f11f4c3815ea52ca22c97010de04a7f49998a3fb683637a8e65`,
and the evaluator image is
`sha256:9ad3bb0e7fbb290c64f7a84a14f918f2155166200e4fb8941405ed34fdc08b10`.
Image admission plus topology inspection prove the exact relay/tool surfaces
and provider-aware Codex workspace-write seccomp boundary locally. Retained D71
evidence additionally proved completion of the combined provider OAuth
declared-gateways topology and H2 live contract. Its Claude v5, Codex v3, H2,
runtime-lock, exact-manifest, and score/report JSON SHA-256 values are respectively
`3f9933394f9b690b04a4f86969af3af0ea6fa538d88154422cd4f354301c70af`,
`da182ffd2853812b4d818aa49f19b8c18c15990c2c90cacf6251ce2be0daf77b`,
`63617d1fd1bdd441071209d5cd885a91546a6ab0cce2cdc28becc724b25cf36d`,
`d0379b6fba4bf7218dc92dd9f5c8238ee69051cfb28c950bc51da4e87c39f537`,
`5c2a849c5109071bef2091f59d6fd6e05810bdfa995d28c762e7213bf7d34723`,
and `23184c223f79435dcddccc63f0bac514422da92a29c38a6fa6de0ada66ea9d50`.
The D71–D76 H2, runtime-lock, manifest, and run values remain immutable historical
evidence but cannot bind D77's then-current gateway program SHA-256
`79fa9d98a10b203f20ea1ab1769bb9140e251b7c9d825b0c4a76ca25d6a811bc`.
Fresh D78 READY/H2 evidence produced two byte-identical then-current runtime locks with
SHA-256 `6abf5714717e07fec10578580cbff4bf4ebae95eaddb417fffbe78366b441a35`;
two production-bound manifests were likewise byte-identical with SHA-256
`05e8da70bf7b86cd38eda6ce8b247713592bb4137093bcd742d05e451db5c22f`,
which was exactly authorized for D79 formal benchmark execution. The canonical command completed all six
scheduled runs with `Scored` dispositions, `clean` audits, sealed source commitments,
and zero infrastructure-invalid, benchmark-invalid, or contaminated outcomes. Codex
completed prefix 4 for all three variants; Claude completed prefix 2 for all three and
then exhausted position 3's canonical 10-Attempt policy. The canonical score/report JSON
SHA-256 is `e89d547a5fd4e5b82242a99c27441787b80561ff0cb98a8b9b0a77bd4a78b97c`,
and the Markdown report SHA-256 is
`4b86f3e4954a9cb30d78a7958a4bfced8735482ac2e60686399c10dd28f4e307`.
Those D78 values are historical. Fresh D90 READY-reuse envelopes have SHA-256
`37a7bb41b52e5bfb51b8aa5af77fa000c77a16b9cca77359037d38cd1d88d2d1`
and `1898e333dd53d6f5c1cd96058fd79dde447a37b7cb91cb712e9e3480c389a5fc`;
the passing D90 H2 artifact has SHA-256
`7dfa26f42ae52eae0b63536d5a8bb05796ed518d512f34378ff85e7c8c9af1f2`
and binds its then-current sidecar SHA-256
`e0906a1422dea8adcf3170cb1468ca4fdf9bc0b5246adc0c08d8b49196ff330b`.
Two D90 runtime-lock builds were byte-identical at
`e9cafe6d27437d011e22cc3e2f1ee77019feddb3436caf064bf98a6525529bb4`;
two long-v1 manifests were byte-identical at
`3d854dc05b8e1c9b10e042e09aa6cccb106dd8fbcc6a4f958d53050af3b595d6`.
The latter was exactly authorized and executed once as D92. It safely stopped at
the twenty-first run's reached position 7 during `usage_sealed`; no audit, score,
or report was produced. The repaired sidecar SHA-256 is
`c9eb2ab637d8c06359aa66a66093e76277a95714be9bc85342278af61e53e933`.
Its bounded-state Codex observer validates large events without accumulating
irrelevant fields; fatal UTF-8, component-array path identity, and exact JSON
whitespace rules fail closed, while Claude keeps its 4 MiB event bound. This source change
made the D90 H2 result, runtime lock, and D91/D92 manifest historical evidence and opened
the replacement gates at that time. D96 later retained passing current H2 evidence,
byte-identical runtime locks, and byte-identical manifest
`3dd8c85b547ac15f544fa095f3959bfe55f9ef2bdd3d2ae6954eae8efbf18a20`.
That manifest was subsequently authorized and partially executed; its authorization is
consumed and it produced no formal score. New formal benchmark execution manifests bind
provider-isolated Claude/Codex FIFO lanes (total two, per provider one), global
`FailedAt` pause behavior, partial status, and exact manifest/status/records/suffix-bound
resume. These feasibility tools do not authorize OAuth repair/enrollment, H2, resume, or
a provider-backed BenchmarkRun; there is no current live formal benchmark execution authorization.
Post-run identity checks found no `aml-*` container, network, or volume. The historical D75 manifest
`cdc396845899af8f6734c3764e8658e46fbd6d8f51f7fe4536e5c9f39950bc66`
was authorized; formal benchmark execution sealed the first scheduled Codex run and then
stopped at the second run's reached task-position-4 `RunAbort`: the Agent close safe
prefix reached `before_usage_seal_completed`, `usage_sealed` failed closed, emergency
cleanup was safe, and the remaining four runs did not start. The experiment correctly
produced no audit, summary, score, or report and left no `aml-*` Docker resource.
