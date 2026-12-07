# learning-v1 runtime audit — 2026-09-18

Read-only audit of saved artifacts and current source. No tests, provider calls, or
experiments were run. These are descriptive engineering observations, not formal
memory-method scores. The latest saved cycle remains partial.

## Inputs and calculation rules

- Latest cycle root: `artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-0014/dispatch/`.
- Its `protocol-manifest.json`: declared runs, positions, lanes, effort and deadlines.
- Its `dispatch-status.json`: per-run completed/started state, position counts and
  `observability` counters and timing aggregates.
- Its `learning-execution-status.json`: protocol completion and scoring status.
- Its `runs/*/position-*.json`: completed-position verdict, `first_green_attempt`,
  candidate timing, evaluation timing, and memory-use observation availability.
- Its `runs/002/sequence-finished.json`: representative typed UNKNOWN learning traces.
- All 14 `artifacts/learning-v1/closed-loop-78ae7c-20260827/cycle-*/dispatch/dispatch-status.json`
  files: engineering-cycle aggregate; each saved cycle is counted once.
- `artifacts/learning-v1/credential-free-validation-20260827/summary.json`: preflight timings.

For status aggregates, sum the relevant per-run counters and each timing field's
`measured_seconds`; measured durations are phase-time sums, not elapsed wall time.
For completed-position aggregates, read each position file once, count its attempts,
and sum candidate and fresh evaluation `timing.duration_seconds`. Reused evaluations
have no fresh evaluation object and contribute no new measured evaluator time.
Do not treat missing observability in older artifacts as zero observed work.
Completed-position totals exclude active partial-position work; status observability
also includes the active evidence it has successfully retained. Neither includes
unsealed work whose duration could not be established. Values below are rounded.

## Scale and declared budgets

The latest manifest declares 2 agents × 3 mechanisms × 4 repositories = **24 runs**,
covering 45 distinct ordered tasks and **270 task-positions** across the treatments.
At 3 attempts per position, that is up to **810 diagnostic invocations**.
The provider FIFO scheduler permits 2 concurrent runs total, 1 per provider lane.

`benchmarks/coding_agent_memory_continuity/suites/learning-v1/suite.yaml:7` declares:
diagnostic medium effort, 1,800s absolute / 600s inactivity; capture low effort / 90s;
evaluation invocation 1,800s and aggregate evaluation phase 3,780s.
Only the diagnostic cap gives 810 × 1,800s = **405 serial phase-hours**;
ideal division between two lanes is **202.5h / 8.44 days**, before other phases.
This is a capacity-budget illustration, **not a runtime prediction**: early success,
partial termination, incomplete runs, and unequal lane work change actual runtime.

## Latest cycle: observed work

The saved cycle has **24 planned, 23 started, 9 completed, 14 partial, 1 not-started**
runs. It completed **147 positions: 73 solved / 74 unsolved**. Its status includes
**337 diagnostic attempts**, **92,547.3s agent time (25.71h)**,
**32,825.3s evaluation time (9.12h)**, **1,982.0s capture time**, and **278.4s cleanup**.
These phase sums overlap across lanes. `protocol_complete=false`,
`formal_score_allowed=false`, `memory_audit_completed=false`, `summary_generated=false`.

Completed-position files alone contain **309 candidates**, distributed as follows:

| Agent / repository | Positions / attempts | Agent hours | Evaluator minutes |
|---|---:|---:|---:|
| Claude / Pandas | 9 / 27 | 2.60 | 4.94 |
| Claude / Django | 40 / 81 | 6.52 | 333.81 |
| Claude / SymPy | 18 / 46 | 3.58 | 4.57 |
| Codex / Pandas | 2 / 6 | 0.55 | 0.48 |
| Codex / Django | 28 / 40 | 1.83 | 150.14 |
| Codex / Sphinx | 32 / 63 | 3.36 | 3.74 |
| Codex / SymPy | 18 / 46 | 2.51 | 4.16 |

Django accounts for **29,037.0s / 30,110.7s (96.4%)** of completed-position fresh
evaluation time. Several position-7 Django evaluations take **875–894s** each.
There are **58 evaluations over 300s**, summing to approximately **28,140s**.
The 73 solved positions first passed on attempt 1 / 2 / 3 in **61 / 10 / 2** cases.
Thus 147 positions consumed 162 attempts beyond their first attempts; 12 positions
first solved on a retry. This supports trying single-attempt target screening,
but is not a causal estimate of the value of retries on a different task sample.

## Repeated repair cycles and validation cost

The 14 cycles total **192 started runs, 54 completed sequences, 626 completed
positions, and 1,657 diagnostic attempts**. Recorded phase sums are **461,087.1s
agent (128.08h)**, **130,246.3s evaluation (36.18h)**, **9,089.1s capture**, and
**1,340.7s cleanup**. Cycles 11, 12 and 13 each started all 24 runs and completed none.
Typed partial counts: position-close-unproven 62; agent-execution-failed 32;
no-progress-stop 23; absolute-timeout-stop 12; candidate-snapshot-failed 6;
environment-open-failed 2; run-execution 1.

These are repair iterations with changing implementations and manifests, incomplete
task coverage, and repeated run identities. They are **not 14 independent statistical
replicates** and must not be pooled into a mechanism-effect estimate.
Credential-free preflight separately recorded Django's 16 real evaluator positions
at **8,310.55s / 2.31h**. Other repository preflights exercised only one real evaluator
position each, so their approximately one-minute times are not full-suite comparisons.
The old 3.028s evaluator mean in `docs/learning-v1.md:45` describes an earlier D97
sample; it does not characterize this latest cycle's Django workload.

## Measurement and effort caveats

- `src/agent_memory_lab/execution/learning_production_source.py:902` sets production
  `memory_use_observed=False`. All 309 completed-position candidates examined have
  this value. Latest status has 75 captures, 30 observed writes, 29 N+1 opportunities,
  and zero observed recall/application. This means **UNKNOWN, not proven non-use**;
  see the reducer in `experiment_orchestrator/learning_evaluation.py:3374` under
  `src/agent_memory_lab/`, and the representative finished-run trace named above.
- In the same evaluation module, `:3090` returns `capture=None` on success, including
  success after retries; explicit capture starts only after unsuccessful diagnostics
  at `:3122`. Autonomous in-task memory writes remain possible. Explicit success
  capture is needed to study the user's proposed successful trial-and-error learning.
- Its `:3337` observes only source position N+1. Related-task transfer may occur later;
  N+1 recall counts cannot substitute for evaluation at the actual related task.
- `src/agent_memory_lab/experiment_orchestrator/learning_production_runtime.py:96`
  returns the same Claude gateway profile for diagnostic/capture, documenting identical
  observed provider parameters for the frozen CLI's two effort flags. At `:120`,
  Codex medium/low profiles are explicitly constructed. Lowering a YAML label alone
  does not establish lower provider reasoning cost: version the profiles and manifest,
  and verify actual gateway parameters. A low-effort smoke result also cannot establish
  effectiveness at another effort level.

Prioritize a small harness smoke path, observable retrieval/injection IDs, explicit
success capture, and independent source→related/unrelated transfer episodes before
another full matrix. Profile Django evaluator phases separately. Keep full regression
acceptance distinct from any cheaper screening tests, and keep model/effort fixed
within each paired memory comparison. Unequal surviving task subsets in these partial
runs prevent direct model or mechanism rankings from the timing table.
