# Claude D79 forensic rerun

`experiment_plans/core-v1/claude-d79-forensic-rerun-v1.yaml` is a post-hoc,
non-comparative evidence-reacquisition plan. It runs exactly these three complete
`flask-extension-sequence` RepositoryScenario chains:

1. Claude Code + Self Improvement Loop
2. Claude Code + AI Wiki No Router
3. Claude Code + none calibration

It does not run Codex. All three Variants have role `diagnostic`, the scheduling policy is
`sequential_diagnostic`, and the plan has a distinct id and run ids. Its summaries therefore do
not replace, append to, or amend the historical D79/core-v1 formal score.

## Safety and authorization

The production loader accepts only the exact checked forensic plan. It validates the complete
repo-owned D78 runtime lock, then derives a manifest-bound runtime subset containing only the
Claude Agent image and Claude gateway profile. The evaluator, frozen core-v1 suite, canonical
AttemptPolicy, project OAuth source, network isolation, cleanup rules, and memory mechanisms stay
unchanged. A near-miss plan fails closed.

Planning performs image admission but does not acquire OAuth, start an Agent, invoke a model, or
create run artifacts. Execution still requires a fresh invocation argument matching the SHA-256
of the exact generated manifest bytes. Existing project OAuth may only be reused from `READY`;
there is no implicit enrollment or repair and no OAuth UI in this path.

Manifests and harness-owned run artifacts live below the ignored `.private-artifacts/` directory,
which is never mounted wholesale into an Agent container or committed. Within each run, candidate
evidence remains under the recorder-owned `records/private-candidate-evidence/` subtree, which is
never Agent-mounted. Evidence is sealed before each private evaluator invocation and receives
`formal_indefinite` retention even though the plan is diagnostic, because this is an explicitly
authorized production-path forensic execution.

## Evidence question

The rerun answers what each newly executed Attempt changed and why its committed evaluator verdict
remained non-green. After execution, `memorylab replay-attempt` can reconstruct every position-3
candidate and authenticate its recorded aggregate outcome. Operator-only analysis may compare the
private observations, Attempt deltas, cumulative patches, repeated edits, and regressions across
the three runs without publishing hidden-test identifiers or details.

One rerun cannot prove that a newly observed failure was the unique historical D79 cause. If the
failure reproduces, the new immutable evidence supports a code-level diagnosis. If it does not,
the defensible finding is that D79 was not reproduced; the already-cleaned historical candidate
state remains unrecoverable.

## Commands

Generate the manifest twice and require byte identity before requesting execution authorization:

```bash
mkdir -p .private-artifacts/manifests

uv run memorylab plan \
  --plan experiment_plans/core-v1/claude-d79-forensic-rerun-v1.yaml \
  --suite benchmarks/coding_agent_memory_continuity/suites/core-v1/suite.yaml \
  --scenario-store benchmarks/coding_agent_memory_continuity/repository_scenarios \
  --output-manifest .private-artifacts/manifests/claude-d79-forensic-v1-a.json \
  --bind-production-runtime
```

Only after the user authorizes the resulting exact digest may `memorylab run` receive that digest
through `--authorize-exact-manifest-sha256`. Old D79 authorization is never reused.
