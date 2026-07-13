# Agent Memory Lab

Agent Memory Lab is a controlled experiment platform for comparing external memory
mechanisms across ordered coding work. The frozen v8.1 protocol and implementation
order are defined in [`docs/design.zh.md`](docs/design.zh.md); canonical domain
language is summarized in [`CONTEXT.md`](CONTEXT.md).

The current implementation includes the credential-free feasibility checks, the
Step 2 contracts, the Step 3 one-Attempt diagnostic slice, and the Step 4
same-CodingTask continuation slice. The latter seals each Attempt as one record,
projects sanitized PublicFeedback back into the same CodingTaskSession, uses a new
revoked grant per Attempt, and reconstructs visible/hidden regression and recovery
evidence offline. It does not authorize or run paid models or formal BenchmarkRuns.

Run the local contract suite with:

```bash
python3 -m pytest
```
