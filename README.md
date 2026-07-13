# Agent Memory Lab

Agent Memory Lab is a controlled experiment platform for comparing external memory
mechanisms across ordered coding work. The frozen v8.1 protocol and implementation
order are defined in [`docs/design.zh.md`](docs/design.zh.md); canonical domain
language is summarized in [`CONTEXT.md`](CONTEXT.md).

The current scaffold implements the credential-free feasibility checks, the Step 2
contracts, and the Step 3 one-task diagnostic slice using ReferenceSolutionAgent,
none memory, Docker, pytest, and offline MemoryAudit. It does not authorize or run
paid models or formal BenchmarkRuns.

Run the local contract suite with:

```bash
python3 -m pytest
```
