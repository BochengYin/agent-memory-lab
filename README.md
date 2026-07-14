# Agent Memory Lab

Agent Memory Lab is a controlled experiment platform for comparing external memory
mechanisms across ordered coding work. The frozen v8.1 protocol and implementation
order are defined in [`docs/design.zh.md`](docs/design.zh.md); canonical domain
language is summarized in [`CONTEXT.md`](CONTEXT.md).

The current implementation includes the credential-free feasibility checks and the
Step 2 through Step 5 diagnostic slices. Two ordered CodingTasks now exercise reset
and continue code-state policies, per-task session replacement, transactional memory
setup/cleanup, run-scoped durable state, observer evidence, the cross-task regression
ledger, MemoryAudit, and append-only position isolation. The credential-free part of
Step 6 now includes provider-neutral `AgentInstructions` / `AgentHookBundle` models,
pinned Claude/Codex renderers, and CLI-backed `CodingAgent` implementations exercised
through deterministic local contracts. The default test suite does not read
credentials or invoke either provider.

Production credential materialization, gateway-only OAuth refresh, and real provider
hook-schema/cadence trust remain explicit feasibility gates. Credential-bearing checks
are separately authorized and documented under `tools/feasibility_checks`; they are not
part of the default suite. Formal BenchmarkRuns remain out of scope at this stage.

Run the local contract suite with:

```bash
uv run pytest
```
