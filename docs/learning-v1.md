# learning-v1 evaluation-driven learning protocol

`learning-v1` is a new, versioned Coding Agent Memory Continuity Benchmark
protocol. Its primary question is not whether a CodingAgent can solve every
CodingTask on its first try. It asks whether a failed authoritative evaluation
becomes durable memory and whether a fresh session can recall and apply that
memory at the next CodingTask.

It does not replace or reinterpret `core-v1` or `long-v1`. Those suites, their
historical outcomes, and any formal scores remain unchanged. `learning-v1`
currently has credential-free protocol models and tests; it is not admitted for
provider-backed formal benchmark execution.

Suite version `1.0.0` reuses the exact four hash-pinned scenario references from
`long-v1`—Django 16, SymPy 10, Sphinx 16, and Pandas 3—for 45 ordered positions.
Reusing immutable scenario inputs makes the protocol contrast interpretable; it
does not reuse a `long-v1` outcome, run record, score, or authorization.

## Why the evaluation question changed

The retained D97 `long-v1` execution established a narrow fact: the first nine
BenchmarkRuns each exhausted five Attempts at position 1, then the tenth run
ended in an infrastructure abort. It did not establish that every memory method
is ineffective or that the hidden tests are inherently too difficult. The old
ordered-progress protocol measured “solve this position within the Attempt
limit” and stopped the run on failure. It did not isolate the chain:

```text
authoritative failure
→ safe diagnostic signal
→ durable capture
→ fresh-session recall
→ later application
```

That made a failed position both a score failure and the end of the observation
window. It also gave too little evidence to distinguish “the Agent did not
understand the failed behavior,” “the memory mechanism did not capture it,” and
“the next session did not retrieve it.” `learning-v1` makes those separate,
typed observations.

The safe aggregate timing metadata from the retained execution points in the
same direction:

- 68 completed evaluation phases took about 205.9 seconds in aggregate, about
  3.028 seconds each on average;
- 48 observed candidate-work intervals took about 472 seconds in aggregate,
  about 9.833 seconds each on average;
- one Agent phase consumed the full 7,200-second absolute timeout and dominated
  wall-clock time.

These are descriptive aggregates, not a new benchmark result and not a claim
about any private test. They show that evaluator runtime was not the dominant
cost in that retained sample; unproductive retries and the very large Agent
timeout were the more important workflow risks.

## What the Agent may see

The evaluator remains authoritative and private. After each failed diagnostic
evaluation, the Agent receives one `StructuredDiagnosticFeedback` value with
exactly two ordered behavior partitions:

| Partition | Public status | Meaning |
|---|---|---|
| `target` | `pass` or `fail` | whether the requested behavior passed |
| `regression` | `pass` or `fail` | whether required existing behavior was preserved |

The rendered feedback uses fixed, behavior-level language. A target failure
asks the Agent to revisit the requested behavior and edge cases; a regression
failure asks it to preserve existing behavior while making the change. This is
real visibility into *where the behavior failed*, without turning the hidden
suite into an open-book test.

The public value never contains hidden test ids or names, selectors, paths,
assertions, source, raw output, stack traces, evaluator implementation details,
provider payloads, credentials, or candidate patches. An infrastructure failure
cannot be projected as diagnostic feedback. It produces a typed partial result
instead of misleading the Agent with a behavior failure.

## Canonical per-position workflow

The schema-2 `learning-v1` suite owns this exact `LearningEvaluationPolicy`:

| Setting | Canonical value |
|---|---:|
| maximum diagnostic Attempts per CodingTask | 3 |
| diagnostic effort | `medium` |
| diagnostic absolute timeout | 1,200 seconds |
| diagnostic no-progress timeout | 600 seconds |
| unchanged-candidate cutoff | 2 consecutive unchanged candidates |
| capture effort | `low` |
| capture absolute timeout | 90 seconds |
| capture no-progress timeout | not applicable |
| ordinary `Unsolved` continuation | enabled |
| feedback policy | `structured_target_and_regression` |

For one CodingTask position, the state machine is:

```text
open a fresh CodingTaskSession
→ start diagnostic Attempt 1 through an asynchronous supervised handle
→ freeze the evaluator snapshot and revoke this invocation's candidate-write grant
→ publish candidate completion strictly before both diagnostic deadlines
→ run the authoritative evaluator
→ if solved: close and seal Solved
→ if not solved: publish structured behavior feedback
→ diagnostic Attempt 2, then at most Attempt 3
→ if still unsolved: run one capture-only phase
→ prove candidate code unchanged during capture
→ close credentials, environment, memory surfaces, and session
→ seal Unsolved and continue to position N+1
```

Diagnostic Attempts for the same position continue the same
`CodingTaskSession`, so feedback can be acted on during that CodingTask. Position
N+1 must open a different session id and a previously unused provider-session
generation. When a capture changed durable memory, the next position's open
request and first candidate evidence must both bind the capture's exact
`memory_after_sha256`; a mismatched state fails closed before evaluation. Durable
`MemoryState` is the declared cross-position carrier; previous chat history is
not.

## Asynchronous diagnostic supervision

The scheduler does not wait inside a synchronous provider call. Each diagnostic
Attempt returns a `LearningDiagnosticHandle`; its `start_async` method starts the
Agent in a separate execution context and returns control. The handle may publish
candidate completion only after the harness has frozen the evaluator snapshot and
revoked that invocation's candidate-write grant. A completion payload that does
not prove both facts is invalid even if it arrived before a deadline.

The `LearningDiagnosticSupervisor`, not the provider adapter, owns the monotonic
clock, candidate-completion timestamp, trusted-progress sequence, and deadline
race. Only harness-owned, strictly sequenced `model_response_completed` and
`authoritative_tool_action_completed` events reset inactivity. The no-progress
deadline is 600 seconds and the absolute deadline is 1,200 seconds; trusted
progress can move only the former. Candidate completion is accepted only when its
supervisor timestamp is strictly earlier than both deadlines. A completion at a
deadline, or any later completion racing with cleanup, is rejected and cannot
reach the evaluator.

When either deadline fires, the supervisor closes event ingress and attempts the
fixed lifecycle exactly once and in order:

```text
revoke → stop → reap → drain
```

The manifest binds this as `equal-four-step-bounded-v1`. The declared
`agent_phase_close` total budget is divided into four equal per-operation budgets;
the supervisor anchors one shared aggregate start/deadline before revoke, and
every operation is bounded by both its quarter-share and the remaining aggregate
budget. Those aggregate timestamps are part of the allowlisted lifecycle evidence,
so a gap between operations cannot manufacture four completed steps outside the
total budget. Cleanup still attempts all four operations after an unproven step,
but cannot certify an over-budget completion. A completed four-step lifecycle produces the scoreless
`DIAGNOSTIC_LIVENESS_STOPPED` partial. A control-operation deadline, operation
failure, wrong or missing completion, or any other unproven step produces the
separate scoreless
`DIAGNOSTIC_STOP_BLOCKED` partial. Neither result is an evaluator infrastructure
failure or an ordinary `Unsolved`, and neither allows evaluator or capture work to
start for that Attempt.

The partial evidence binds the stop decision and lifecycle to the exact Attempt
id, CodingTask position and Attempt number, Agent session id, provider-session
generation, and memory-state hash at session start. Session close receives the
already-recorded diagnostic lifecycle. Its Agent-phase-close timing is therefore
`ReusedTiming` bound to that lifecycle evidence id, not a second measured close
or a second timeout budget. The aggregate close interval covers only the
remaining finalization, memory, credential, environment, and isolation surfaces.
A late candidate remains absent from the sealed partial. The close evidence also
copies the lifecycle's exact `completed`, grant-revoked, process-stopped,
process-reaped, and streams-drained facts; seal and status validation reject any
drift between the two records.

If that exact reused lifecycle is incomplete, its matching close facts remain
typed `DIAGNOSTIC_STOP_BLOCKED` when all remaining close surfaces are safe. If a
downstream finalization, memory, credential, environment, or isolation surface is
unsafe, or started work has no usable close evidence, the broader reason is
`POSITION_CLOSE_UNPROVEN`. Neither classification is an infrastructure failure.

This commit closes only the credential-free supervisor and evidence contract. It
has no production `LearningDiagnosticHandle` adapter and production admission is
fixed false. Evaluator invocation, capture, and whole-session close are still
synchronous adapter seams. Their own typed policy/evidence validation remains in
force, but this implementation must not be described as end-to-end live bounded
execution until those seams have cancellable production supervision and fresh
live admission evidence.

`Unsolved` is an ordinary learning verdict included in protocol-complete,
non-formal method aggregation. It is not `Exhausted`, `FailedAt`,
`InfrastructureInvalid`, `BenchmarkInvalid`, or `ExperimentContaminated`, and it
does not terminate the remaining ordered CodingTasks. It does not by itself
authorize a formal score. Lifecycle, evidence, evaluator, or isolation failures
remain typed partial failures and do not get relabeled as ordinary `Unsolved`.

## Exact unchanged-candidate reuse

Every diagnostic Attempt seals a candidate product-tree SHA-256 and an
`EvaluationSemanticCommitment` covering evaluator identity, runtime,
configuration, invocation plan, and authoritative guard assets. Evaluation may
be reused only when all of the following are true:

The commitment is not accepted as caller-supplied opaque hashes. The harness
compiles it from the actual typed evaluation request using domain-separated
canonical JSON: evaluator id/runtime/configuration; invocation identity,
visibility, order, phase, and target/regression partition; required partitions;
and every authoritative guard's safe execution/scoring descriptor, including
identity, visibility, source and mount paths, content hash, selector, role,
flaky policy, expected phase, active positions, and repository-test routing.
The separate `evaluation_request_context_sha256` binds request phase, candidate
Python path, repository source bundle/revision/upstream, policy-resolution id,
and the complete resolved policies. Public evidence persists only the canonical
digests, not private evaluator content. Candidate, manifest expectation, and
evaluator result must all equal that compiled value.

- the current candidate tree is byte-for-byte identical to the immediately
  preceding evaluated tree;
- candidate lineage starts at that exact preceding tree;
- the evaluator semantic commitment is identical;
- the source evaluation completed, is scorable, and did not have an
  infrastructure failure.

The current Attempt then records `EvaluationReuseEvidence` and `ReusedTiming`
that bind the source Attempt and source evaluation. It also proves the evaluator
was not invoked. Reuse never infers a pass, crosses a semantic change, or hides
candidate drift.

The consecutive unchanged cutoff is two. In the canonical three-Attempt path,
an unchanged Attempt 2 reuses Attempt 1 and establishes streak one; an unchanged
Attempt 3 reuses the immediately preceding sealed result, reaches streak two,
and stops diagnostics. Thus an all-unchanged three-Attempt path invokes the
evaluator once rather than three times.

## Capture-only phase

After the final failed diagnostic feedback, the harness opens exactly one
`LearningCaptureRequest`. This is a separate, low-effort, 90-second Agent phase;
it is not a fourth Attempt and it does not run the evaluator. Its fixed prompt
contains only the structured behavior feedback and asks the Agent to save the
learning in the declared durable memory surface for a later CodingTask.

Capture evidence binds:

- the final failed Attempt and feedback ids;
- memory-state hashes before and after capture;
- candidate-tree hashes before and after capture, which must be equal;
- the manifest-bound `candidate-read-only-workspace-lease-v1`, issued before
  Agent start for the exact session, capture id, and candidate tree;
- exact lease/enforcement evidence ids, activation before Agent start, absence
  of candidate write capability throughout, zero write attempts, and lease close;
- measured timing and the `low` effort policy;
- grant revocation, process reap, and stream-drain completion.

Capture may update only the declared memory surface. Candidate code is read-only
for this phase. Before/after tree equality is a secondary integrity check, not
permission proof: a transient write followed by restoration still violates the
read-only lease and fails closed. Missing, malformed, timed-out, or unsafe capture evidence makes
the sequence partial and forbids formal scoring; it is never treated as an
ordinary unsolved position. An unchanged memory hash is still a truthful,
completed capture attempt, but `memory_write_observed=false`; reports must not
promote it into a captured learning signal.

## Fresh-session recall and application evidence

Each later diagnostic candidate may identify prior capture ids that were
observably recalled and the subset observably applied. Applied ids must first be
recalled, must refer to captures available to that fresh position, and cannot be
asserted when memory-use observation was unavailable.

Finished and partial reducers reconstruct that available set in manifest
position order. A candidate may reference only an earlier capture with an
observed durable-memory write—not a same-position, future, foreign, or
unchanged-memory capture—and references retain registry order. Capture,
read-only lease, and enforcement-evidence identities are globally unique within
the sequence. Canonical sealing and status generation repeat this validation;
they do not trust the runner's transient registry.

Every position uses a session id and provider-session generation not seen in the
completed prefix. All Attempts within one position bind the same generation and
session-start MemoryState hash. Every position close seals a
`terminal_memory_state_sha256`, including solved positions and unchanged capture
paths. When capture exists, that terminal hash must equal
`capture.memory_after_sha256`; in every case position N's terminal hash must equal
the session-start hash at N+1. Only the capture id's eligibility as a learning
signal depends on an observed write.

For every capture with an observed durable-memory state change at position N,
`LearningSignalTrace` records at position N+1:

- `recalled_at_next_position = observed | not_observed | unknown`;
- `applied_at_next_position = observed | not_observed | unknown`.

If position N is the final position, there is no N+1 opportunity; the trace
truthfully records no observed position and `unknown` rather than inventing a
success or failure. Reports must show the opportunity denominator. These are
protocol observations that the declared memory was recalled or applied. They do
not by themselves prove that memory causally produced a later pass.

## Typed timing and liveness

Learning records never use a missing or fabricated duration as zero:

- `MeasuredTiming` records start, end, and duration in one named monotonic clock
  domain;
- `ReusedTiming` points to the exact prior evidence whose operation was reused;
- `NotRunTiming` gives a fixed reason code and no numeric duration.

The diagnostic no-progress clock may be reset only by strictly sequenced,
harness-owned `model_response_completed` or
`authoritative_tool_action_completed` events. Candidate stdout, log volume,
heartbeats, repeated text, and provider-private payloads are not progress.
`AgentPhaseStopEvidence` distinguishes `absolute_timeout` from
`no_progress_timeout` and binds the last accepted progress event. The supervisor
replaces adapter-supplied diagnostic Agent timing and progress with its own
monotonic observations before candidate validation; adapter timing cannot extend
either deadline. `CandidateCompleted` and the public candidate evidence use the
same replay rule: progress sequence must be exactly `1..N`, timestamps cannot
move backwards or follow completion, each event must arrive strictly before the
then-current absolute and inactivity deadlines, and completion must also be
strictly before both. Seal/status recursively replay this chain rather than
trusting an already-constructed tuple.

Timing must cover the diagnostic Agent phase, evaluation or exact reuse,
feedback projection, capture, and lifecycle close. Recall/application evidence
is bound to the later candidate evidence rather than inferred from transcript
text after the fact.

On a normal candidate path, lifecycle close records separate measured intervals
for Agent-phase close, finalization, memory cleanup, and environment close. Normal
Agent close must also prove close completion, candidate-write-grant revocation,
process stop, process reap, and stream drain; measured timing alone is not a
closure proof. After a diagnostic deadline, Agent-phase close instead records
`ReusedTiming` pointing to the exact four-step diagnostic lifecycle evidence and
copies those five facts from it; only the three remaining close phases are
measured and covered by the aggregate close interval. Each measured interval is
checked against its own manifest deadline, while distinct public evidence ids
bind credential destruction and isolation. Aggregate timing, every close-phase
timing, credential destruction, and isolation identities are globally unique
across completed positions and any active partial close, so one session's proof
cannot be stitched onto another. Seal and status generation rebuild that
registry. At the artifact boundary they also recursively revalidate the complete
typed evidence graph—position, Attempt, candidate, evaluation/reuse, feedback,
timing, capture, close, and partial active evidence—before hashing allowlisted
fields. Mutating a nested frozen value therefore cannot bypass its own invariant
through a valid-looking parent. An aggregate interval alone cannot prove these
individual barriers.
`agent_phase_close_safe` and
`remaining_close_safe` remain separate public predicates;
`continuation_safe` requires both.

## Completion, reporting, and scoring barrier

A complete `LearningSequenceFinished` may contain both `Solved` and ordinary
`Unsolved` positions. It requires every declared position to be consecutive and
sealed with a terminal MemoryState plus continuation-safe Agent close,
finalization, memory cleanup, environment close, credential destruction, and
isolation evidence. Protocol-complete results may be
aggregated into a clearly labeled, non-formal method-performance report with at
least:

- completed, solved, and unsolved position counts;
- capture-attempt and observed-memory-write counts;
- `captured_signal_count` (only observed durable-memory writes become signals);
- observed N+1 recall count;
- observed N+1 application count.

`LearningSequencePartial` always has `formal_score_allowed=false`. Position-open
failure, evaluator infrastructure failure, invalid lineage or reuse evidence,
invalid capture, a typed liveness stop, blocked diagnostic cleanup, or unproven
close/cleanup/isolation all produce this partial state. An exact incomplete
diagnostic lifecycle with matching Agent-close facts and safe remaining close
retains `DIAGNOSTIC_STOP_BLOCKED`; missing or unsafe downstream close becomes
`POSITION_CLOSE_UNPROVEN`. Its active-position evidence retains the trustworthy
Attempt prefix, any typed active candidate and stop evidence, and any completed
capture so the partial artifact has something concrete to seal. Partial progress
may be rendered as status, but never as a complete formal score.

The experiment-level barrier remains stricter: even the non-formal
`LearningExperimentReport` requires an exact manifest cover in which every
BenchmarkRun is `LearningSequenceFinished`. NotStarted and partial runs are not
failures to relabel or silently remove; they make the complete report
unavailable. The report records `protocol_complete=true` and
`formal_score_allowed=false`; it is not the formal summary or score. MemoryAudit,
formal summary, and formal scoring remain unavailable in this credential-free
commit. A future formal path must retain the all-runs-complete barrier and
additionally require an admitted production manifest with fresh live runtime
evidence and fresh exact authorization.

The public execution-status wire makes that barrier inspectable without exposing
private evidence. `LearningExecutionCompleted` binds the exact manifest bytes and
every manifest run in ordinal order; each run binds its complete consecutive
position-evidence commitments. It fixes `protocol_complete=true` while
`memory_audit_completed`, `summary_generated`, `formal_score_allowed`, and
`formal_score_generated` are all false. A separate `LearningExperimentReport`
may summarize the complete evidence without changing those formal-stage flags.
The decoder rejects any run id, ordinal, position, or manifest-byte drift.
Before producing those commitments, status construction also replays every
manifest-owned execution policy against the recursively validated evidence:
diagnostic effort/absolute/no-progress settings, fresh-evaluation duration,
capture effort/absolute duration, diagnostic-stop timeouts, and normal or reused
close aggregate/per-phase deadlines. Runner-time checks are not treated as a
substitute for artifact replay.

`LearningExecutionPartial` binds the same exact manifest plus:

- completed runs in canonical manifest order and their complete
  position-evidence commitments;
- zero or more current partial runs, each run's active position,
  completed-position prefix, and hash-only partial evidence seal;
- the exact remaining NotStarted position partition for those runs and every
  later NotStarted manifest run; and
- one fixed `LearningPartialReason`, never a raw provider or evaluator message.

`protocol_complete`, `memory_audit_completed`, `summary_generated`,
`formal_score_allowed`, and `formal_score_generated` are all fixed false for a
partial status. A pre-run interruption therefore keeps every run NotStarted; an
exact full manifest cover is represented by `LearningExecutionCompleted`, not by
an audit-incomplete partial reason. Because provider lanes can progress
concurrently, the completed set need not be one global ordinal prefix: a
later-ordinal peer may finish while the other lane seals a partial run. Exact
manifest partition and lane-local FIFO validation distinguish that case from a
skipped run. Status seals contain only stable ids, manifest ordinals, task
positions, SHA-256 values, and byte counts. They never contain raw
credentials, provider payloads, private evaluator details, or candidate patches.

## Conservative time bounds

Compared only as protocol ceilings, the historical five-Attempt `long-v1` path
allowed up to `5 × 7,200 = 36,000` seconds of Agent work at one unsolved
position. The canonical learning path allows at most
`3 × 1,200 + 90 = 3,690` seconds for diagnostics plus final capture. The
difference is 32,310 seconds of Agent-phase ceiling before evaluator and
lifecycle overhead. This is ceiling arithmetic, not a measured time saving.

The new policy also removes at most two diagnostic Agent phases and two fresh
evaluations from a five-failure path. Exact unchanged-candidate reuse can avoid
two more evaluator invocations in the all-unchanged three-Attempt path. The
600-second no-progress deadline may stop a stalled phase earlier, but no saving
is claimed unless trusted-progress evidence demonstrates it. Capture adds up to
90 seconds by design because memory formation is now part of what the benchmark
measures.

## Manifest, runtime, and authorization boundary

The suite bytes bind the scenarios, learning policy, and ordinary lifecycle
deadlines. A `LearningProtocolManifest` additionally binds:

- exact suite bytes and scoring protocol;
- declared CodingAgent ids;
- every ordered BenchmarkRun's id/ordinal, scenario hash, CodingAgent,
  Variant/MemoryMechanism, repetition, and full ordered CodingTask ids;
- the provider-isolated lane identities, provider/CodingAgent bindings,
  lane-local FIFO run order, total concurrency limit, per-lane limit, and strict
  serial-per-provider rule; the lanes must exactly partition the declared runs;
- the evaluator semantic commitment expected at every planned position;
- capture prompt commitment;
- exact-evaluation-reuse, timing schema, and diagnostic-stop control-policy ids;
- zero or one runtime binding per declared CodingAgent; every present binding
  must contain exactly one diagnostic profile followed by one capture profile.

The diagnostic-stop control policy is fixed to
`equal-four-step-bounded-v1`; its four equal per-operation ceilings are derived
from the manifest's Agent-phase-close deadline rather than selected by an
unrecorded runner setting.

The manifest labels its schedule as `full_declared_matrix` or
`diagnostic_subset`. The full label requires a balanced product of all declared
CodingAgents, method pairs, scenarios, and consecutive repetitions; expansion
from a selected scenario subset is always labeled diagnostic. Both labels bind
an exact denominator, but a diagnostic-subset report must never be presented as
the full suite result.

Each `LearningPhaseRuntimeProfile` binds requested/resolved model ids, phase
effort, both timeouts, the invocation-profile SHA-256, and a fresh live-evidence
SHA-256. Missing, duplicate, reordered, or policy-drifted phase profiles fail
closed. `phase_runtime_profiles_declared` becomes true only when every declared
CodingAgent has its exact two-profile binding.

Declaring all phase profiles still does not admit production execution. There is
currently no production asynchronous diagnostic-handle adapter;
`production_execution_admitted` is fixed false in the current credential-free
manifest contract, and `require_production_runtime()` fails closed.

Consequently, a credential-free complete manifest cover can exercise the
protocol and produce a non-formal method-performance report, but it cannot set
`formal_score_allowed=true`, publish a formal leaderboard score, or claim a
provider-backed benchmark result.

At the private evaluator boundary, a dedicated adapter validates the exact phase
request/result, the suite-resolved learning policy, and an authoritative
evaluator semantic commitment before invoking the fixed-vocabulary projector.
The returned evidence contains no private result or detail field; it carries
only safe verdicts, hashes, ids, and typed timing.

The existing production runtime lock cannot authorize this protocol. Its Codex
profile fixes `reasoning_effort=high`, while `learning-v1` requires `medium`
diagnostics and `low` capture. Claude expresses runtime effort through different
provider parameters, and no cross-provider equivalence may be assumed. The new
Codex phase-specific declared-gateway profile is a credential-free contract
preimage, not production admission.

Before any provider-backed formal learning execution, both providers require
fresh phase-specific runtime evidence, a newly bound production runtime and
exact experiment manifest, and a new explicit authorization for those exact
bytes. Current and historical exact-manifest authorizations are consumed and
cannot be reused. No planning command, local test, documentation change, or
previous authorization grants live execution authority.

This work does not authorize OAuth repair/enrollment, H2, or any provider-backed
BenchmarkRun. It does not rebuild, retag, or replace the frozen production image
and does not read or persist raw credentials, provider payloads, private
evaluator details, or candidate patches.
