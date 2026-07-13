# Agent Memory Lab

Agent Memory Lab is a controlled experiment platform for comparing external memory
mechanisms across ordered coding work. The frozen v8.1 protocol and implementation
order are defined in [`docs/design.zh.md`](docs/design.zh.md); canonical domain
language is summarized in [`CONTEXT.md`](CONTEXT.md).

The current implementation includes the credential-free feasibility checks and the
Step 2 through Step 5 diagnostic slices. Two ordered CodingTasks now exercise reset
and continue code-state policies, per-task session replacement, transactional memory
setup/cleanup, run-scoped durable state, observer evidence, the cross-task regression
ledger, MemoryAudit, and append-only position isolation. Step 6's provider-neutral
`AgentInstructions` / `AgentHookBundle` models and pure Claude/Codex renderers are also
contract-tested without reading credentials or invoking either provider.

Production OAuth adapters, real provider hook-schema/cadence trust, and isolated
credential materialization remain explicit authorization and feasibility gates. This
repository does not authorize or run paid models or formal BenchmarkRuns.

Run the local contract suite with:

```bash
uv run pytest
```
