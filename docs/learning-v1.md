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
| diagnostic absolute timeout | 1,800 seconds |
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
race. Only harness-owned, strictly sequenced `model_response_completed`,
`authoritative_tool_action_completed`, and frozen-CLI structured
`agent_session_tool_completed` events reset inactivity. The no-progress
deadline is 600 seconds and the absolute deadline is 1,800 seconds; trusted
progress can move only the former. Candidate completion is accepted only when its
supervisor timestamp is strictly earlier than both deadlines. A completion at a
deadline, or any later completion racing with cleanup, is rejected and cannot
reach the evaluator.

### Payload-free live diagnostic trace

Liveness and observability are separate. The production diagnostic adapter emits
an allowlisted activity trace for Agent-process start/running/output/completed/failed, model
request admission, response start/rate-limited streaming activity, response
completion/failure/cancellation, authoritative tool mediation, and hook dispatch.
It also incrementally projects the provider CLI's JSONL session envelope without
retaining the JSONL: Claude `system/init`, assistant, tool-use/tool-result, hook
response, and result milestones; Codex thread/turn, reasoning, message, and tool-item
start/update/completion milestones. Session ids, item ids, tool names, commands,
arguments, paths, text, usage objects, and every other payload field are discarded.
Each event contains only supervisor-owned monotonic time, source/kind, strict
source and aggregate sequence numbers, and an optional link to a trusted-progress
sequence. It never contains provider messages, tool names or arguments, commands,
paths, candidate content, evaluator details, credentials, or raw stdout/stderr.
Production diagnostics also append one `supervisor_checkpoint` every 60 seconds.
That checkpoint proves the supervisor/event-writer loop is still running during a
completely quiet interval; it is not Agent activity and never resets inactivity.
The bounded process loop independently publishes `agent_process_running_observed`
at the same cadence only after confirming the child has not exited. Together these
events distinguish a live-but-silent child from a live monitor whose child already
ended; terminal process activity distinguishes a normal return from timeout/error
return without retaining the exception or output. None of these process events is
trusted progress.

Current production adapters further split an abnormal terminal into the fixed,
payload-free categories `agent_process_output_limit_exceeded`,
`agent_process_deadline_exceeded`, `agent_process_execution_failed`,
`agent_process_observation_failed`, and
`agent_process_execution_and_observation_failed`. Historical
`agent_process_failed` remains decodable, but new evidence does not use that
aggregate when the harness can identify the owning boundary. These terminal facts
remain untrusted and never extend a deadline. The learning Agent-process capture
envelope is bounded to 64 MiB across stdout and stderr; bytes are used only by the
in-memory provider-session parser and are not copied to public artifacts. Exceeding
that bound terminates and reaps the process and emits the typed output-limit fact.

Gateway-progress observer shutdown uses the Agent phase's remaining absolute deadline. A normal
Agent exit is therefore not reclassified merely because a bounded background control read takes
slightly more than two seconds. If observation still fails, the journal records the first exact,
payload-free substage: observer loop, observer stop/join, final progress drain, or session-projector
finish. The read-only, cursor-bound progress command may retry a transport/command failure at most
twice after its first invocation and only within the unchanged Agent deadline. JSON, schema,
binding, history, or other evidence failures remain first-attempt terminal. The learning transport
separately counts authoritative
`model_request_admitted` events. When the exact per-Attempt request cap is reached it emits
`agent_process_model_request_limit_exhausted`, which remains untrusted activity. Claude's
success-subtype/error-flag/nonzero terminal envelope is accepted as a completed bounded Agent phase
only when this transport-owned cap proof is true; all other nonzero or schema-invalid results remain
fail closed. Adapter parser failures use payload-free categories for event schema, session identity,
tool-action schema, result cardinality/status, and model-turn count; no raw event or error text enters
the journal. The pinned Claude stream may replay the same terminal result object. The parser collapses
only an exact field-for-field replay; any divergent second terminal still fails closed as
`result_cardinality_invalid`. This comparison is transient and in memory, so no raw provider result
is added to public artifacts.

Session-envelope start, update, reasoning, message, and turn events remain
untrusted activity. An exact Claude tool-result or Codex tool-item-completed
outer event emitted by the frozen CLI and projected by the harness atomically
creates `agent_session_tool_completed` trusted progress; tool identity, output,
and payload are discarded. `model_response_completed` and harness-proven
`authoritative_tool_action_completed` remain trusted as well. Process output and
response streaming remain visible but cannot keep a stalled Attempt alive, and
no progress can extend the 1,800-second absolute deadline. The sidecar's
cursor protocol reclaims only events already acknowledged by the observer; a real
history gap remains an integrity failure instead of being hidden by a heartbeat.

The dispatcher appends each accepted activity to per-run
`diagnostic-activity.jsonl`, appends each completed revoke/stop/reap/drain step to
`diagnostic-control.jsonl`, and records position-close/finalization/memory-cleanup/
environment-close/credential-destruction/isolation stages in
`position-lifecycle.jsonl`. Every record is flushed and fsynced. These live
journals are diagnostic and non-formal;
once the Attempt terminates, the same allowlisted trace is recursively validated
inside the sealed candidate or partial run evidence. An interrupted live journal
must not be treated as a score or as proof of missing activity.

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
but cannot certify an over-budget completion. A completed four-step lifecycle produces the
reason-specific scoreless `DIAGNOSTIC_ABSOLUTE_TIMEOUT_STOPPED` or
`DIAGNOSTIC_NO_PROGRESS_STOPPED` partial. Historical
`DIAGNOSTIC_LIVENESS_STOPPED` evidence remains decodable but is not emitted by
current adapters. A control-operation deadline, operation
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

If a CodingTask position was allocated but no Agent phase ever started, the close
record uses `NotRunTiming(infrastructure_failure)` for Agent close and keeps all
five Agent-close facts false. It still runs the remaining finalization, memory,
environment, credential-destruction, and isolation phases. A safe downstream
close therefore preserves truthful cleanup evidence without claiming the position
was continuation-safe or inventing an Agent-close duration.

If diagnostic or capture work raises after the Docker Agent-phase context has
already sealed its close evidence, the adapter recovers that exact typed evidence
instead of discarding it behind the operation failure. A non-normal Agent work
outcome still cannot produce candidate or capture evidence, but `EXCEPTION` or
`DEADLINE` does not invalidate an otherwise exact revoked, quiescent, drained
close. This keeps the original typed diagnostic/capture failure authoritative
instead of replacing it with `POSITION_CLOSE_UNPROVEN`. Position finalization also
distinguishes failure while entering the environment phase from failure while
leaving it. Historical aggregate `environment_phase_failed` values remain
decodable; current evidence uses `environment_phase_enter_failed` or
`environment_phase_exit_failed`. Neither refinement exposes the exception or
provider payload, and neither allows failed finalization to bypass the remaining
memory, environment, credential-destruction, or isolation work.

The same teardown rule applies after close has started: cancellation or a failed
Agent-close validation/finalization/memory stage records that stage as incomplete but cannot
short-circuit later finalization, memory reconciliation, or credential-aware environment close.
Even when both environment-close result reads fail, the trace emits terminal failed
environment/credential/isolation stages instead of ending silently. If those later
surfaces are proven, the public partial retains their positive facts while
`continuation_safe=false`; if terminal memory, credential destruction, environment
close, or isolation cannot be proven, the position remains
`POSITION_CLOSE_UNPROVEN`. A Docker-only emergency cleanup is not a substitute for
releasing the in-process project OAuth lease.

The credential-free supervisor and evidence contract are also implemented by a
concrete production `LearningDiagnosticHandle` adapter. Evaluator invocation,
capture, and whole-session close use the same asynchronous cancellable operation
supervisor with an exact `cancel → stop → reap → drain` lifecycle. These adapter
bindings and their unit/integration regressions do not themselves admit live
execution: end-to-end live bounded execution additionally requires current
provider readiness, phase-specific live evidence bound to the exact adapters, a
new production manifest, and authorization for those exact bytes.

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
learning in the declared durable memory surface for a later CodingTask. The
fixed instruction bounds execution to at most one durable-memory update and
requires immediate termination after it returns; when no writable durable
surface is declared, the Agent must terminate immediately without a write.
These instructions do not extend or otherwise move the 90-second deadline.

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
read-only lease and fails closed.

Production capture uses the cancellable operation supervisor and the same
payload-free Agent-process, model-gateway, authoritative-tool, hook, and coarse
session-envelope event vocabulary as diagnostic observability. Accepted events
are append/fsync'd to `capture-activity.jsonl`. A 30-second
`supervisor_checkpoint` proves the capture supervisor/writer loop remains live,
but is not Agent progress. Exact model-response and authoritative-tool
completion are linked to trusted-progress sequence numbers only to explain what
the capture was doing; neither event moves the fixed 90-second absolute deadline.
No provider text, tool name/arguments, command, path, candidate patch, evaluator
detail, credential, or raw output enters this trace.

Capture supervision keeps four terminal classes separate:

- `CAPTURE_DEADLINE_STOPPED`: the 90-second deadline was reached and the exact
  `cancel -> stop -> reap -> drain` lifecycle completed;
- `CAPTURE_STOP_BLOCKED`: the deadline was reached but that stop lifecycle was
  not completely proven;
- `CAPTURE_OPERATION_FAILED`: capture ended unsuccessfully before the deadline;
- `CAPTURE_EVIDENCE_INVALID`: capture completed normally, but its returned
  memory, lineage, read-only-lease, or close evidence failed validation.

Each remains scoreless and carries no private exception. Missing, malformed,
timed-out, or unsafe capture evidence makes the sequence partial and forbids
formal scoring; it is never treated as an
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
harness-owned `model_response_completed`, `authoritative_tool_action_completed`,
or frozen-CLI structured `agent_session_tool_completed` events. Candidate stdout,
log volume, heartbeats, repeated text, session start/update activity, and
provider-private payloads are not progress. Safe,
rate-limited activity observations may record that those runtime surfaces were
active, but they cannot reset inactivity.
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

On a candidate path, lifecycle close records separate measured intervals
for Agent-phase close, finalization, memory cleanup, and environment close. Agent
close safety is independent of the Agent work outcome and must prove close completion, candidate-write-grant revocation,
process stop, process reap, and stream drain; measured timing alone is not a
closure proof. When normal close cannot seal, public evidence retains only a
typed failure category, an allowlisted close operation, and an optional
allowlisted safe reason; exception text and provider payload remain private, and
individually proven grant/process/stream facts are not erased. After a diagnostic
deadline, Agent-phase close instead records
`ReusedTiming` pointing to the exact four-step diagnostic lifecycle evidence and
copies those five facts from it; only the three remaining close phases are
measured and covered by the aggregate close interval. Each measured interval is
checked against its own manifest deadline, while distinct public evidence ids
bind credential destruction and isolation. Failed memory cleanup also retains a
canonical tuple of payload-free typed subreasons: mount detach, reconciliation
attribution/unavailability, deadline, or capture-memory mismatch. Mount detach
may be retried once only while the original cleanup deadline remains open;
reconciliation is not retried because it is not assumed idempotent. Aggregate
timing, every close-phase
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
typed capture deadline/stop/operation/evidence failure, a typed diagnostic
liveness stop, blocked diagnostic cleanup, or unproven
close/cleanup/isolation all produce this partial state. An exact incomplete
diagnostic lifecycle with matching Agent-close facts and safe remaining close
retains `DIAGNOSTIC_STOP_BLOCKED`; missing or unsafe downstream close becomes
`POSITION_CLOSE_UNPROVEN`. Its active-position evidence retains the trustworthy
Attempt prefix, any typed active candidate and stop evidence, and any completed
capture so the partial artifact has something concrete to seal. Partial progress
may be rendered as status, but never as a complete formal score.
Production `CodingTaskEnvironment` open failures are projected as the fixed,
payload-free `POSITION_ENVIRONMENT_OPEN_FAILED` reason. Workspace materialization,
memory setup, Agent-session start, task-entry snapshot, and adapter-handoff failures
have their own fixed stage reasons. Every path that has allocated setup or environment
resources must independently prove memory reconciliation plus environment, credential,
and isolation destruction; otherwise the public reason is
`POSITION_OPEN_CLEANUP_UNPROVEN`, regardless of the original stage. Adapter construction
cannot lose ownership of a returned raw source: it supervises a pre-Agent close before
publishing `POSITION_ADAPTER_HANDOFF_FAILED`. Raw exception messages, provider output,
credential material, candidate patches, and evaluator details never enter that evidence.
Run-owned frozen transient trees are removed by the versioned cleanup adapter after public
evidence publication; the remover may
restore owner write permission only inside that exact tree and its run-owned
parent in order to delete read-only snapshots.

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
concurrently, the sealed set need not be one global ordinal prefix: a
later-ordinal peer may finish while the other lane seals a partial run. A
continuation-safe partial may also be followed by later completed or partial
runs in the same FIFO lane; only an exact NotStarted suffix may follow the
sealed lane prefix. Exact manifest partition and lane-local FIFO validation
distinguish those cases from a skipped run. Status seals contain only stable ids, manifest ordinals, task
positions, SHA-256 values, and byte counts. They never contain raw
credentials, provider payloads, private evaluator details, or candidate patches.

## Conservative time bounds

Compared only as protocol ceilings, the historical five-Attempt `long-v1` path
allowed up to `5 × 7,200 = 36,000` seconds of Agent work at one unsolved
position. The canonical learning path allows at most
`3 × 1,800 + 90 = 5,490` seconds for diagnostics plus final capture. The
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

Declaring all phase profiles still does not admit production execution.
`production_execution_admitted` is fixed false in the credential-free protocol
manifest contract, and `require_production_runtime()` fails closed. A separate
`LearningProductionManifest` may admit the concrete asynchronous diagnostic,
evaluator, capture, and session-close adapters only when every exact adapter,
frozen image commitment, current phase-specific live-evidence seal, and provider
readiness gate agrees.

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

The learning loader may verify the frozen Agent/gateway/evaluator images and other
static declarations against that historical lock using the exact historical
sidecar digest, then derive new gateway-profile and execution-environment seals for
the current sidecar. This is only a static, non-formal learning base: historical H2
admission is explicitly not transferred. The ordinary formal runtime loader stays
strict and rejects the historical lock when the current sidecar differs.

Before any provider-backed formal learning execution, both providers require
fresh phase-specific runtime evidence, a newly bound production runtime and
exact experiment manifest, and a new explicit authorization for those exact
bytes. Current and historical exact-manifest authorizations are consumed and
cannot be reused. No planning command, local test, documentation change, or
previous authorization grants live execution authority.

Fresh runtime evidence schema v2 also binds the SHA-256 of the exact production
gateway sidecar source used by the execution adapter. Admission rejects evidence
from an older sidecar even when its Agent image, provider, phase, and other
runtime commitments still match. A Codex response may survive an incomplete HTTP
chunk terminator only when the unpoisoned stream has already supplied an exact
`response.completed` terminal event for the expected model together with valid
nonnegative input/output usage. A nonterminal response, missing usage, model
drift, or earlier parser failure remains `response_stream_incomplete`; no raw
provider event is admitted into public evidence.

The frozen Codex CLI `0.144.1` JSONL contract includes `collab_tool_call` as a
tool item and `error` as a non-tool item. The Agent adapter counts a collab item
once across its started/updated/completed lifecycle, while unknown item types
remain fail closed as `tool_action_schema_invalid`. The live session projector
retains only the existing payload-free tool lifecycle kinds; collaborator ids,
prompts, tool arguments, results, and other provider fields are discarded.

The production dispatcher accepts only new absolute public-artifact and private
transient roots. It rejects a relative root before creating either tree or
starting a lane, because every downstream workspace, memory-surface, and Docker
bind identity must remain absolute from the dispatch boundary onward.

The dispatcher separates temporary continuation gating, permanent admission
closure, and emergency cancellation. A continuation-safe Partial first pauses
all new run starts; only after its emergency cleanup, public result publication,
status publication, and transient removal succeed does the gate reopen and FIFO
dispatch continue. A Partial without complete Agent-close, finalization, memory,
environment/credential, and isolation proof permanently closes admission. An
external stop or an unproven emergency-cleanup/credential/isolation boundary
also sets the separate emergency-cancel signal. Diagnostic and capture deadlines
use operation-local stop signals and never set either global signal themselves.

This work does not authorize OAuth repair/enrollment, H2, or any provider-backed
BenchmarkRun. It does not rebuild, retag, or replace the frozen production image
and does not read or persist raw credentials, provider payloads, private
evaluator details, or candidate patches.

## Latest authorized non-formal production execution (2026-08-18)

The authorized current-binding readiness action completed on 2026-08-18 without credential
recovery: Claude and Codex were already `READY` at generations 889 and 964. Claude diagnostic and
capture completion took 4.095890 and 4.317508 seconds; Codex took 2.653228 and 2.002779 seconds.
Both 20-second capture deadline-cancellation probes passed with cancel, stop, reap, and drain
completed, write grants revoked, processes quiescent, streams drained, and no credential or provider
payload persisted. The four canonical phase-evidence seals expire at
`2026-08-19T08:55:56Z`.

Two same-time builds were byte-identical, canonical round-trip and current-time admission passed,
and the exact manifest was
`artifacts/learning-v1/fresh-probes-20260818T085556Z-v17-v9-v3-v14-v16-v5-no-dispatch/current-manifest/production-manifest.json`:
`239468` bytes, SHA-256
`07f19aeb9fe4bd9b413966c2eb7782d60dcd83b610e83b8630a9b8e5e1b9f948`, 24 runs / 270 positions,
Claude and Codex FIFO lanes with per-lane concurrency 1 / global concurrency 2,
`production_execution_admitted=true`, and `formal_score_allowed=false`. It binds diagnostic v17,
capture v9, evaluator v3, position source v14, environment factory v16, dispatcher v5, sidecar
`569931fee81bf20103cd1e14d62700c6b32671d6e977cb9be2000526b27c33f2`, the frozen Agent image, and
12 frozen evaluator images. It was authorized and dispatched exactly once; that authorization is
consumed. The public terminal root is
`artifacts/learning-v1/production-07f19aeb9fe4bd9b-dispatch-1`.

Terminal status is 24 planned / 17 started / 9 `LearningSequenceFinished` / 8 `Partial` / 7
`NotStarted`, with 140 completed positions (78 Solved / 62 ordinary Unsolved), zero dispatcher
failures, `protocol_complete=false`, no experiment report or score, and
`formal_score_allowed=false`. Claude completed FeatureBench-Pandas none and AI Wiki (3/3 each,
0 Solved), all three Django methods (16/16 each; self-improvement 10 Solved, none 10, AI Wiki 6),
while its Pandas self-improvement was Partial before a completed position and all three SymPy runs
were NotStarted. Codex completed all three Django methods (16/16; AI Wiki 12 Solved,
self-improvement 11, none 11) and Sphinx none (16/16, 10 Solved). Its three SymPy runs were Partial
after 5, 5, and 7 completed positions; its three FeatureBench-Pandas runs were Partial after 1, 0,
and 0; Sphinx AI Wiki was Partial after 4 positions (2 Solved), leaving Sphinx self-improvement
NotStarted. Public typed reasons for the eight Partial runs are absent, so no private cause is
inferred.

The public finalization retained evidence byte-count/SHA-256 seals but did not project diagnostic
Attempt counts, fresh/reused evaluation counts, capture attempts/writes, N+1
recall/application opportunities/observations, or Agent/evaluation/capture/cleanup typed timings.
Those required metrics are therefore unavailable in the public artifact and no method ranking is
claimed. Cleanup removed the transient root and left zero managed containers and volumes. H2 was
not run; the frozen Agent and evaluator images were not rebuilt, retagged, or replaced.

The gateway budget contract is `oauth_subscription_unlimited` with no finite money or token limit;
therefore the manifest cannot claim a dollar ceiling. It limits each diagnostic or capture
phase-attempt to 100 model requests with provider-request concurrency 4. A conservative declared
phase-deadline envelope is about 35.2 days wall time for two equal 135-position lanes running in
parallel, plus host scheduling overhead; ordinary positions should be much shorter.

## Sanitized run observability projection (2026-08-21)

The missing D129 public projection is fixed for future executions without changing or backfilling
the historical artifact. `learning-execution-status/v2` adds one exact
`LearningRunObservabilityProjection` to every present completed or partial run commitment. The
same projection is published in `learning-production-status/v2`; a normal
`LearningSequencePartial` now places its allowlisted `failure_code` in both the projection and the
run state's `typed_failure_reason`, while dispatcher infrastructure failures keep their separate
typed enum.

The allowlist contains only diagnostic Attempt, fresh/reused evaluation, capture attempt, observed
memory-write, and N+1 recall/application opportunity/observation counts; Agent, evaluation,
capture, and cleanup timing aggregates contain Measured/Reused/NotRun counts and measured seconds.
Active Partial evidence is included when it is already typed: a stopped diagnostic contributes its
supervisor-owned interval, capture failure contributes its measured operation interval, and close
evidence contributes its four typed cleanup substages. The projection has no identity, path,
selector, assertion, output, free-form exception, provider/evaluator payload, credential, or
candidate-patch field.

Canonical v1 decoding remains available for existing status bytes. Encoding rejects a mixture of
legacy and projected run commitments; new builder output is v2, while a historical v1 artifact
remains v1 and cannot acquire facts that were never published. Deterministic runner reproductions
verified `diagnostic_no_progress_stopped` at exactly 600 seconds and
`capture_deadline_stopped` at exactly 90 seconds, plus per-run preservation of
`evaluation_operation_failed` and `position_close_unproven`. A finished N+1 fixture verified one
memory write, one recall/application opportunity, and one observed recall/application. These are
protocol observability tests only: no provider probe, H2, BenchmarkRun, formal report, score, image
rebuild, or manifest dispatch was performed. The dispatcher and safe-writer bindings are now v6
and v9, so any future production execution requires fresh current-binding runtime evidence, a new
exact manifest, and new exact authorization.

## Latest authorized non-formal production execution (2026-08-26)

The exact manifest with SHA-256
`84143b7ee03ba1a884ddbd09203d9f85116a12385ae4fd59f47ad04da49334df` was dispatched exactly
once and its authorization is consumed. The terminal public status is 24 planned, 18 started, 6
`LearningSequenceFinished`, 12 `Partial`, and 6 `NotStarted` runs. Across the finished prefixes,
133 positions completed: 70 `Solved` and 63 ordinary `Unsolved`. There was no dispatcher failure,
complete manifest cover, experiment report, or score; `formal_score_allowed` remained false.

The finished runs were Claude FeatureBench-Pandas none and self-improvement, Claude Django none
and self-improvement, Codex Django none, and Codex Sphinx AI Wiki. The twelve typed Partial reasons
were six `diagnostic_no_progress_stopped`, two `diagnostic_agent_execution_failed`, two
`diagnostic_absolute_timeout_stopped`, and two `position_close_unproven`. The remaining six Claude
runs were NotStarted after an unsafe close; Partial and NotStarted runs remain unscored.

The public trace proves the two Agent-execution partials share one narrower failure stage: a
gateway observer-loop failure was recorded after a provider-session terminal completion, followed
by the aggregate observation failure. The old trace did not retain whether the loop failure was a
control transport, control protocol, activation-state, activity-projection, or unclassified
failure, so no behavioral fix is inferred from it. The two position-close partials also expose
different boundaries: one failed memory reconciliation after Agent/finalization/environment and
credential close had completed; the other reused an unproven diagnostic revoke and then could not
enter finalization. Existing public evidence does not contain the missing cleanup substage or the
underlying Agent close operation, so those causes cannot be reconstructed retroactively.

Payload-free observability now retains canonical cleanup observations as fixed
surface/kind/attribution/count tuples and retains an unproven diagnostic revoke's fixed Agent-close
category, operation, allowlisted reason, and completed-operation count. Gateway observer failures
also emit a second fixed untrusted activity kind distinguishing control transport, control
protocol, activation poisoning, activity projection, and unclassified failure. Raw exceptions,
paths, provider payloads, evaluator details, credentials, and candidate patches are never
published. Deterministic filesystem injections proved both contribution-refusal and cleanup-boundary
classification. A real frozen-Docker AI Wiki memory-write close passed, so ordinary durable writes,
the frozen image, and the common Docker topology are not sufficient to reproduce the historical
cleanup failure.

The frozen-Docker close reproduction was then expanded to the historical Django position-13
boundary. Every one of the first 13 positions wrote a distinct payload-free durable AI Wiki memory
file, so each capture changed the memory-state hash rather than relying on an idempotent rewrite.
All 13 positions reached `LearningSequenceFinished`; reconciliation, memory cleanup, environment
close, and isolation were proven at every boundary in 434.04 seconds. Managed containers, volumes,
and networks returned to zero. This rules out repeated AI Wiki accumulation through position 13 as
a sufficient cause; it does not invent the missing task-specific reason from the old artifact.

The current host bindings are diagnostic adapter v18, capture adapter v9, evaluator operation v3,
position source v15, environment factory v18, dispatcher v6, and safe writer v10. The current
sidecar SHA-256 is
`9ffac153ac50f9f28e548641bc343bd2d9e0925bae27b85418b616cf48b96e53`. Focused and
expanded regressions passed 149, 327 (6 opt-in skips), 126, 38, and 358 (6 opt-in skips) tests; the
real frozen-Docker AI Wiki close passed separately. One 20-millisecond deadline-window test failed
once under combined load and then passed five consecutive isolated reruns, so the production
deadline was not changed. New Claude/Codex phase-specific runtime evidence is required before a new
exact no-dispatch manifest can be generated. No H2, image rebuild/retag, push, or historical artifact
rewrite was performed.

A subsequent deterministic sidecar reproduction isolated a separate observer control-plane defect.
The old implementation used the 256-event control-response page limit as the entire unacknowledged
Attempt-history buffer. At the exact formal request cap, 100 valid synthetic requests produced 400
payload-free progress events before the first cursor read; the old code dropped event 257, permanently
set `history_complete=false`, and the host correctly failed closed with a control-protocol error. The
repair keeps every response page at 256 events but uses a separate bounded 4096-event history buffer,
which exceeds the current formal profile's 3280-event maximum. The exact reproduction now returns two
pages of 256 and 144 events. A second RED→GREEN proves Attempt activation rejects any declared
request/concurrency/deadline combination whose calculated event bound exceeds 4096; the capacity
guarantee therefore cannot be invalidated by future policy drift. Gateway/Docker regressions passed
173 tests with one exact-image opt-in
skip; learning supervision/admission/source regressions passed 406 tests with six opt-in skips.
This does not change the 600/1800/90-second protocol or promote any untrusted event to trusted
progress. Because the historical D132 artifact did not contain the newly allowlisted reason, this
confirmed code defect is not claimed retroactively as the unique historical failure; the next fresh
execution will distinguish any recurrence without inference.

## Consumed v6/v9 no-dispatch production manifest (2026-08-25)

The authorized readiness action found Claude and Codex already `READY` at generations 1102 and
1270, so no credential recovery, repair, enrollment, or UI was run. Current-binding diagnostic and
capture-completion probes passed for both providers. Claude took 4.202678 and 4.546728 seconds; its
canonical payload-free evidence seals are
`055241bf61f4819660034386bbe8d9be45b77c06c41c589f2c17d30658560659` (1232 bytes) and
`9313eadd8e40c7e5e463df1264119f38a8be0a90ae559cfc556a6ebbf30a739e` (1222 bytes). Codex took
3.579014 and 2.683999 seconds; its seals are
`0d8efa5c94a7f7db3c277d85e50137ebe083924de03862e63698f134865525ff` (1260 bytes) and
`cd171e0571dbf140a356b2775d1934f8097ed96b2e06c685d1255635468ea92c` (1247 bytes).

Both independent 20-second capture deadline-cancellation probes passed cancel, stop, reap, and
drain; write grants were revoked, processes were quiescent, streams were drained, and no credential
or provider payload was persisted. Claude retained 45 payload-free activity observations / 2
trusted-progress completions in its 1356-byte evidence with SHA-256
`9365b8cae8c7d8de52feb198c37b18d89e9e47cf1b56a0c8ec20e43eb7b4a4ad`; Codex retained 12 / 1 in
its 1338-byte evidence with SHA-256
`d00197902ffeffbc094fb7b20d83c2f7bde075f448879c025386d0e48d1f48e7`. The four phase evidence
commitments expire at `2026-08-26T09:51:29Z`.

Two same-time manifest builds were byte-identical; canonical decode/re-encode and actual-time
admission passed. The exact no-dispatch manifest is
`artifacts/learning-v1/fresh-probes-20260825T095129Z-v17-v9-v3-v14-v16-v6-writer-v9-no-dispatch/current-manifest/production-manifest.json`:
239468 bytes, SHA-256
`84143b7ee03ba1a884ddbd09203d9f85116a12385ae4fd59f47ad04da49334df`, 24 runs / 270 positions,
Claude and Codex FIFO lanes with per-lane concurrency 1 / global concurrency 2,
`production_execution_admitted=true`, and `formal_score_allowed=false`. It binds diagnostic v17,
capture v9, evaluator operation v3, position source v14, environment factory v16, dispatcher v6,
safe writer v9, sidecar
`569931fee81bf20103cd1e14d62700c6b32671d6e977cb9be2000526b27c33f2`, the frozen Agent image,
and 12 frozen evaluator images. Managed container/volume and transient-root counts are zero. No H2,
BenchmarkRun, image rebuild/retag, or dispatch was performed. Dispatch requires a new exact-digest
authorization while the evidence is current.

## Previous authorized non-formal production execution

The exact `239468`-byte manifest with SHA-256
`5123b67fcd69914643755d0a643d324b67119dd3ccdda7b6b6d6abadb169c91f` was dispatched exactly once.
Its authorization is consumed. The terminal public status is 24 planned, 17 started, 5
`LearningSequenceFinished`, 12 `Partial`, and 7 `NotStarted` runs. Ninety-one positions completed:
42 `Solved` and 49 ordinary `Unsolved`. There was no dispatcher failure, complete manifest cover,
experiment report, or score; `formal_score_allowed` remained false.

The completed runs were all three Claude FeatureBench-Pandas methods (3/3 positions each, all
ordinary Unsolved), Claude Django self-improvement (16/16, 9 Solved / 7 Unsolved), and Codex SymPy
none (10/10, 3 Solved / 7 Unsolved). The twelve typed Partial runs comprised two
`candidate_snapshot_failed`, two `position_close_unproven`, six
`diagnostic_no_progress_stopped`, one `diagnostic_absolute_timeout_stopped`, and one
`position_task_entry_failed`. Seven later runs remained NotStarted after the unsafe task-entry
boundary closed global admission. Partial and NotStarted runs remain unscored.

Payload-free deterministic reproductions established four distinct causes. Workspace task-entry
snapshots raced Git's automatic background maintenance; new per-workspace repositories now disable
that maintenance, and five consecutive task-entry snapshots passed. Claude cancellation after an
accepted provider response incorrectly replaced the observed response status with a synthetic
cancellation status; the sidecar now retains the response status and records cancellation
independently. Frozen CLI tool-result/tool-item completion events were omitted from semantic
progress even though they are harness-owned completions; they now extend the 600-second inactivity
deadline, while stream/output/running heartbeats remain untrusted and the 1,800-second absolute
ceiling is unchanged. Finally, a Django full-suite invocation could omit a CLI-addressable target
without an infrastructure failure; evaluator v3 runs each addressable label in an isolated ordinal
segment, requires a parsed named result and zero exit for every segment, and still checks every
unaddressable selector against exact full-run result keys. Missing, duplicate, or zero-test
segments fail closed.

The real frozen ReferenceSolutionAgent validation passed all 16 Django positions in 8,669.02
seconds. The independent production-learning two-position prefix passed in 735.69 seconds, the
fully real legacy two-position prefix passed in 2,082.37 seconds, and a payload-free
single-real-evaluation diagnostic passed in 401.09 seconds. The corresponding public classifier
evidence is retained under
`artifacts/learning-v1/credential-free-diagnostics/django-position-2-classifier-v4.json`.
High-risk local regressions passed 333 tests with 5 expected opt-in skips; the post-v3 production
gate passed 206 tests with 5 expected opt-in skips, the evaluator-v3 focused gate passed 61/61,
compile and diff checks passed, and Ruff/Black/isort were unavailable locally.

Current host contracts bind diagnostic adapter v17, capture adapter v9, evaluator operation v3,
position source v14, environment factory v16, dispatcher v5, and sidecar SHA-256
`569931fee81bf20103cd1e14d62700c6b32671d6e977cb9be2000526b27c33f2`. The frozen Agent and twelve
evaluator images were not rebuilt, retagged, or replaced. Old runtime evidence and every dispatched
manifest authorization are stale or consumed. A new provider-backed execution therefore requires
fresh phase-specific evidence for the current bindings, generation of new exact manifest bytes, and
a new authorization for that one digest; no H2 is implied.

## Historical authorized non-formal production execution (2026-08-15)

The exact `239468`-byte manifest with SHA-256
`64906b6721ffe1f241212022e6ca2990c96be6558dd67ee6b07f85c343b83182` was dispatched exactly once.
Its authorization is consumed. The terminal public status is 24 planned, 8 started, 4
`LearningSequenceFinished`, 4 `Partial`, and 16 `NotStarted` runs. Thirty-five positions completed:
12 `Solved` and 23 ordinary `Unsolved`. There was no dispatcher failure, complete manifest cover,
experiment report, or score; `formal_score_allowed` remained false.

The finished runs were all three Claude FeatureBench-Pandas methods (3/3 positions each, all
ordinary Unsolved) and Codex SymPy self-improvement (10/10, 3 Solved / 7 Unsolved). Claude Django
self-improvement completed five solved positions before a position-close Partial. Codex SymPy
AI Wiki and none each completed five positions (2 Solved / 3 Unsolved) before typed
`diagnostic_no_progress_stopped` partials. Codex FeatureBench-Pandas self-improvement completed one
ordinary-Unsolved position before a position-close Partial. Ordinary Unsolved positions continued
as required; Partial prefixes were not scored.

Payload-free evidence established two close-control root causes. First, an operation could finish
with a validated `AgentPhaseClosePartialRecord` containing proven process-stop, quiescence, and
stream-drain operations, while the control adapter looked only for a complete phase seal and
reported every control as unproven. The adapter now projects only those exact safe-prefix facts;
it deliberately does not report grant revocation from a `REVOKING` record. Second, a usage-seal
rejection forced environment destruction before position finalization and mount reconciliation.
Post-destruction mount detach is now an idempotent success only when typed close evidence proves
environment destruction and evidence integrity. The sidecar now returns a payload-free exact
model-observation subreason instead of the previous aggregate reason.

Dispatcher v5 distinguishes protocol completeness from batch isolation. A Partial may continue to
the next run only when process stop/reap/drain, memory cleanup, environment and credential
destruction, and isolation are all proven. Finalization or terminal grant-seal failure remains
false, keeps the result `Partial`/unscorable, and still prevents a report. The current bindings are
diagnostic adapter v16, capture adapter v9, position source v14, environment factory v15,
dispatcher v5, evaluator operation v2, and sidecar SHA-256
`a341654a76b96af1dd87c20175924ad7b2988183533e6c54ee1fbe97eace7e7a`.

Focused regression groups passed 25/25 adapter, 80/80 Docker control-plane, 98 passed / 5 opt-in
skipped production-source, 14/14 dispatcher, 70/70 sidecar, 107/107 learning-core, 94/94 production
runtime, and 13/13 production-learning tests. The first combined unit/integration run produced 2681
passes / 8 skips / 73 failures. One isolated-import failure exposed a missing
`agent_session_trace.py` source-closure dependency and passed after the closure declaration was
corrected. Four real-Docker failures were traced to test-only one/two-second daemon-operation
budgets: the typed evidence showed candidate timeout attribution was correct but later container
create/start exhausted the same short control budget. The three 30-second hang fixtures now use a
10-second invocation / 25-second phase test budget, and the unrelated mount test uses a 10-second
environment test budget; the complete Docker integration file then passed 15/15. The remaining 68
are the expected fail-closed frozen-image or historical runtime-lock source/evidence drift after
host changes. The frozen image lock
was not updated, rebuilt, retagged, or replaced. No provider probe, credential recovery, H2, or
second BenchmarkRun dispatch was performed after the fix. New Claude/Codex phase-specific fresh
runtime evidence is required before a new no-dispatch exact manifest can be generated.

## Historical authorized non-formal production execution (2026-08-11)

The exact `239468`-byte manifest with SHA-256
`1d1231f259eedc111ed489c4b906fb6b6a227b4e0f5f4a00f27a6959ea5c1339` was dispatched exactly once
on 2026-08-11. Its authorization is consumed. The run ended with 24 planned, 3 started, 2
`LearningSequenceFinished`, 1 `Partial`, and 21 `NotStarted` runs. Twelve positions completed:
2 `Solved` and 10 ordinary `Unsolved`. There was no dispatcher failure, complete manifest cover,
experiment report, or score; `formal_score_allowed` remained false.

Claude / FeatureBench-Pandas / none finished 3/3 with public result seal
`38fff9e62d340a56eae38b54c8c763c43944b3ca026943b55339a4518a243089`. Claude /
FeatureBench-Pandas / AI Wiki also finished 3/3 with public result seal
`aa684cc01a825ae312f38c2517e5dda09cab080c981499ff302d1d86bf724452`; both were 0 Solved / 3
ordinary Unsolved. Codex / SymPy / AI Wiki completed its first six positions (2 Solved / 4 ordinary
Unsolved) and stopped at position 7 with typed `diagnostic_no_progress_stopped`; its public result
seal is `334a75cbdcec9b937ec60ac36b598c66aca62aa74c8b569b927a50be7d0af70f`.

The payload-free trace shows that position 7 Attempts 1 and 2 completed in about 249 and 259 seconds
with many fixed-protocol tool-item completions and exit-zero. Attempt 3 observed one failed model
response at about 7 seconds, then reached the 600-second semantic no-progress deadline with only
process-running checkpoints and coarse output heartbeats. It had no later model, tool, or turn
completion. Ordinary output/running activity therefore remains untrusted; trusting it would conceal
the reproduced stall. The four diagnostic stop operations completed, and finalization, memory
cleanup, environment/credential close, and isolation all remained proven; `finalization_completed`
was true. Public transient cleanup completed and managed Docker container/volume counts returned to
zero.

The matrix-wide interruption came from the older rule that every Partial permanently closed global
admission even after a continuation-safe close. Dispatcher v4
(`17bfc7f253701d75fd6787a8d4ffbf2965cb84295c309dc8251e0d28bd69cec4`) now gates new starts until
that safe Partial's cleanup, result/status publication, and transient removal complete, then resumes
both FIFO lanes. Unsafe Partial evidence still closes admission and emergency cleanup failure still
cancels in-flight work. Status validation now permits completed or partial results after a sealed
continuation-safe Partial while retaining a strict NotStarted suffix. RED-to-GREEN dispatcher/status
tests passed, followed by 284 passed / 1 opt-in skipped learning regressions, 65/65 adjacent unit
tests, and 69 passed / 2 Docker-environment skips in the sidecar integration suite. This host-side
change does not make the consumed manifest reusable and does not authorize another dispatch.

The existing D123 Claude/Codex diagnostic and capture evidence remains current because this fix
changes only the host dispatcher and status partition, not diagnostic v14, capture v8, environment
v13, the frozen Agent image, or evaluator images. Two in-memory builds using the same whole-`second`
timestamp were byte-identical; canonical round-trip, written-file SHA-256, and admission at the
actual current time passed. The new no-dispatch manifest is
`artifacts/learning-v1/post-safe-partial-dispatch-v4-20260810T233600Z-no-dispatch/current-manifest/production-manifest.json`:
`239468` bytes, SHA-256
`342c3dd39ae6bcbe0f767006201a3cb94c63e89eb85d42155a17f38471887795`, exact 24 runs / 270
positions, Claude and Codex FIFO lanes with 12 runs each, per-lane concurrency 1 / global
concurrency 2, and `formal_score_allowed=false`. Its evidence expires at `2026-08-11T12:21:06Z`
for Claude and `2026-08-11T12:22:16Z` for Codex. The artifact tree contains only the manifest; it
has not been dispatched and requires a new exact-digest authorization.

## Bounded closed-loop authorization

Per-manifest one-shot authorization made every fresh-evidence or adapter-seal rotation require a
new user round trip even when the experiment semantics were unchanged. The closed-loop contract
keeps exact SHA-256 authorization at both boundaries: one canonical outer authorization binds the
complete suite/run/position/method scope, FIFO lanes and concurrency, frozen Agent image,
evaluator catalog, and all 12 evaluator images; every dispatch still derives and passes the exact
SHA-256 of that admitted production manifest to the existing dispatcher.

Only fresh runtime evidence and current canonical adapter seals may rotate inside the grant.
Protocol, deadline, model, repository/task scope, image, evaluator catalog, lane, concurrency, or
formal-score drift fails closed. Interactive credential enrollment, H2, image mutation, push, and
formal scoring remain forbidden; existing-source credential recovery is allowed only if readiness
requires it. The ungranted canonical request is
`artifacts/learning-v1/closed-loop-authorization-20260827/authorization.json`, 3553 bytes, SHA-256
`78ae7c5716a829c24cce870abdeb4ea8717dc0c1a636594374f9883634912d4a`. It covers 24 runs / 270
positions across the exact four scenarios and three methods. It does not authorize dispatch until
that one outer digest is explicitly authorized.

The standing grant is now executable through `memorylab learning-closed-loop`. Before any provider
probe, the command verifies the outer digest and static suite/runtime/image scope. Its canonical
append-only journal makes probe, manifest, dispatch, repair, and terminal-completion transitions
recoverable without replaying an uncertain dispatch. Every cycle still passes the newly generated
manifest's exact SHA-256 into dispatcher v7; only exact all-Finished cover with a non-formal report
seals terminal completion. Partial, NotStarted, a typed probe stop, or incomplete cover enters the
next repair cycle. Public, journal, and private roots must be distinct exact paths below the repo;
H2, interactive enrollment, image mutation, push, and formal scoring remain outside the command.

The current frozen credential-free preflight is complete. Django exercised all 16 positions with
real routed evaluator containers; SymPy, Sphinx, and FeatureBench/Pandas walked all declared
positions with one real frozen evaluator position per repo and credential-free traces for the
remainder. All four repo groups passed. The one observed RED was a preflight-harness control-flow
bug that overwrote otherwise passing synthetic trace results with failure outcomes; the same SymPy
repro passed after removing that overwrite. The payload-free result is sealed at
`artifacts/learning-v1/credential-free-validation-20260827/summary.json` with SHA-256
`464213878d016521a3adfb29a304aac9c25af89694b32272c408575edbe1aac6`. The exact standing scope's
24 public run ids/ordinals, provider-lane FIFO order, concurrency, runtime-evidence commitments,
expected/hard timing domains, and stop conditions are sealed in
`artifacts/learning-v1/closed-loop-authorization-20260827/scope-preview.json`, with its current
SHA-256 recorded by the adjacent seal. Its consumed source
manifest is preview-only; fresh evidence must still produce a newly admitted exact inner manifest.
