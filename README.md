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
  --plan path/to/experiment-plan.yaml \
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
run. `memorylab run --experiment-manifest <resolved-experiment.json>` currently fails
closed after validating the manifest and never starts a BenchmarkRun.

`memorylab score` and `memorylab report` require one `--run-record-file` for every
`--run-summary`, paired in argument order. Each summary is a deterministic cache bound
to its append-only `records.jsonl` by a source seal and exactly one terminal summary
commitment. Scoring verifies the commitment's exact record prefix and recomputes the
summary semantic SHA-256, so records remain the sole fact source; missing, unsafe,
malformed, mismatched, or summary-tampered evidence fails closed.

Before formal execution, the remaining real-environment gates are OAuth
materialization and gateway-only refresh, provider-native hook schema/cadence/trust and
idempotency, and exact production image-digest/tool-surface verification. These checks
are documented under `tools/feasibility_checks`; formal execution still requires a new
explicit authorization.
