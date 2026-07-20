# Agent Memory Lab

Agent Memory Lab is a controlled experiment platform for comparing external memory
mechanisms across ordered coding work. The frozen v8.1 protocol and implementation
order are defined in [`docs/design.zh.md`](docs/design.zh.md); canonical domain
language is summarized in [`CONTEXT.md`](CONTEXT.md).

The working tree implements Steps 1 through 9 as credential-free/local vertical
slices:

- Disposable container and process feasibility checks that do not inspect host
  credentials.
- The typed protocol core, validators, policy resolution, append-only run records,
  authoritative guard verification, transactional memory setup/cleanup, isolated Git
  workspaces, diagnostic Docker execution/evaluation, retries, ordered CodingTasks,
  regression evidence, audit, and raw/effective outcome plus disposition separation.
- Claude Code and Codex agent adapters and setup renderers exercised only through
  deterministic local contracts; no provider is invoked by the default suite.
- Pinned `AIWikiNoRouterMemory` and Self Improvement Loop mechanism adapters, plus
  `NoneMemoryMechanism`, seeded-readonly, and synthetic diagnostic mechanisms.
- The four-task Flask `flask-extension-sequence` scenario and hash-pinned `core-v1`
  suite, validated with the local ReferenceSolutionAgent rather than a real model.
- Deterministic experiment manifests, a balanced scheduler, outcome/regression/
  efficiency metrics, JSON and Markdown reports, and the `memorylab` CLI.

Steps 1 through 9 have passed repository-wide credential-free/local verification. The
implementation remains at the formal-execution gate, and no formal BenchmarkRun has
been started.

Useful free local commands include:

```bash
uv run pytest

uv run memorylab validate-suite \
  --suite benchmarks/coding_agent_memory_continuity/suites/core-v1/suite.yaml \
  --scenario-store benchmarks/coding_agent_memory_continuity/repository_scenarios \
  --evaluator-image swe-chain@sha256:b5bf087e258648eb81438dab7a8b8a841309202899e65ff6f4f3143ebde72d0f

uv run memorylab validate-scenario \
  --scenario-root benchmarks/coding_agent_memory_continuity/repository_scenarios/flask-extension-sequence \
  --suite benchmarks/coding_agent_memory_continuity/suites/core-v1/suite.yaml \
  --evaluator-image swe-chain@sha256:b5bf087e258648eb81438dab7a8b8a841309202899e65ff6f4f3143ebde72d0f

uv run memorylab plan \
  --plan experiment_plans/core-v1/batch-1-preflight-proposal.yaml \
  --suite benchmarks/coding_agent_memory_continuity/suites/core-v1/suite.yaml \
  --scenario-store benchmarks/coding_agent_memory_continuity/repository_scenarios \
  --output-manifest /tmp/resolved-experiment.json

uv run memorylab score \
  --experiment-manifest /tmp/resolved-experiment.json \
  --run-summary path/to/run-1-summary.json \
  --run-record-file path/to/run-1/records.jsonl
```

The two validation commands fail closed unless the evaluator image is an exact
`name@sha256:<digest>` reference already present in the local Docker daemon. They do
not pull or build an image, inspect credentials, start an Agent, or invoke a model.
Executable validation resolves suite-owned policies, verifies scenario membership and
content hash, materializes every CodingTask, and runs both the pristine task-entry and
Attempt evaluation plans so attempt-only selectors are exercised. Every planned
observation must finish as `PASS` or `FAIL`, guard assets must remain verified, and all
evaluator containers must be proven removed.

For schema/hash checks when Docker is intentionally unavailable, replace
`--evaluator-image ...` with `--structural-only`. That mode prints `Structural only:
executable baseline UNVERIFIED` and must not be treated as executable validation.

`memorylab plan` validates and displays the resolved run count, balanced order,
independent Agent/close deadlines, and maximum-duration estimate without starting a
run. The checked-in `batch-1-preflight-proposal.yaml` is a planning/feasibility proposal,
not formal BenchmarkRun execution authorization. Its single repetition is deliberately
minimal and does not claim statistical sufficiency. `memorylab run` re-resolves the
original plan, suite, scenario store, policies, and schedule; requires their result to
exactly match the resolved manifest; and requires a current-invocation
`--authorize-exact-manifest-sha256` value bound to that manifest's exact bytes. The
authorization is intentionally not stored in the plan or resolved manifest. The command
still fails closed without a complete production runtime composition and does not create
the requested artifact root before that composition and plan-wide formal admission pass.

`memorylab score` and `memorylab report` require one `--run-record-file` for every
`--run-summary`, paired in argument order. Each summary is a deterministic cache bound
to its append-only `records.jsonl` by a source seal and exactly one terminal summary
commitment. Scoring verifies the commitment's exact record prefix and recomputes the
summary semantic SHA-256, so records remain the sole fact source; missing, unsafe,
malformed, mismatched, or summary-tampered evidence fails closed.

The deterministic local image/runtime gate is closed at current Agent image
`sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9`,
derived from exact parent
`sha256:962fd586896fcc75292619fa8df07e1bca3c25944547a3722103e99f5e23f9dd`
(itself provenance-bound to
`sha256:5bd4388e26bf2f11f4c3815ea52ca22c97010de04a7f49998a3fb683637a8e65`),
and evaluator image
`sha256:9ad3bb0e7fbb290c64f7a84a14f918f2155166200e4fb8941405ed34fdc08b10`;
local verification combines exact image admission with topology inspection of the
relay, tool surface, isolation, and provider-aware Codex workspace-write seccomp
contract. The remaining real-environment gates are a
successful official Claude/Codex OAuth materialization and refresh through the declared
gateways, followed by one successful H2 v12 provider-native hook live result. The
project-owned one-time enrollment and H2 flows have not yet sealed a passing current
retained envelope, so both OAuth readiness and H2 live evidence remain `OPEN`.
Enrollment is the only path allowed to display provider OAuth UI; later H2 and formal
runs can only reuse pre-existing READY project Keychain items. Current retained OAuth
evidence requires `agent-memory-lab.claude-oauth-refresh-live/v5` for Claude and
`agent-memory-lab.codex-declared-gateways-refresh-live/v3` for Codex. Claude v4 and
Codex v2 envelopes are historical evidence only and are rejected by the current
runtime lock. The pre-D51 live-login entrypoints are retired as current gates; only
the explicit project enrollment command may start provider login or OAuth UI.
The current H2 v12 contract SHA-256 is
`8b61e47af7d468a22b9e96a867a4690043de1dd065c2a4aa640e299b3dde34e4`;
its sanitized capture/live result/provider evidence/project OAuth lifecycle/model
observation schemas are v8/v9/v8/v1/v2.

The separate credential-free D53 proof runs the current production image with
`--cap-drop ALL` and adds exactly `CHOWN`, `DAC_READ_SEARCH`, `KILL`, `SETGID`,
and `SETUID` for root-only credential-store preparation. It requires Agent/provider
uid 10001 to retain no permitted or effective capabilities and proves the production
`mkdir -> chmod -> chown -> verify` preparation order without `FOWNER`,
`DAC_OVERRIDE`, privileged mode, a bind mount, or credentials.

Claude v5 retains the corrected confinement semantics first introduced by historical
v4: it does not compare `/home/agent`, `/workspace`, and `/tmp` across whole Agent
Attempts, because provider session, cache, and workspace writes are expected there.
It instead combines an exact pre/post snapshot around only the same-action, quiescent
forced-expiry mutation, Docker inspection proving a read-only rootfs with the exact
declared tmpfs topology and no host mounts, and a bounded terminal scan for then-known
access/refresh secret encodings. That scan is deliberately limited: it does not claim
coverage of transient, deleted, or derived encodings. The credential-free hook
relay assigns one non-reusable dispatch id per provider delivery and only replays a cached
result for a transport retry of that same id; it does not claim provider-level
exactly-once. These checks are documented under `tools/feasibility_checks`; no formal
BenchmarkRun has started, and formal execution still requires exact-manifest authorization.

Claude READY-reuse materialization failures retain only one of four fixed outer phases.
After a proven bootstrap abort, an `initial_generation` failure may additionally retain
the separately pinned `claude-ready-reuse-materialization-diagnostic-v1` contract
(`754dac296a5501d5b8e8e193b5d325f6bedcb2768b7b98ecb1c2abd72cecf5a9`): one closed
internal phase, three request counts, and seven credential-state booleans. It never
retains token or scope content, provider output, or raw exceptions, and it does not
widen the declared OAuth routes.
