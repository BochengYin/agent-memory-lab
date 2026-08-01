# Agent Memory Lab

Agent Memory Lab is a controlled experiment platform for comparing external memory mechanisms
across ordered coding work while keeping the surrounding protocol explicit and reproducible.

## Language

**Agent Memory Lab**:
The controlled experiment platform that composes memory mechanisms, agents, execution,
evaluation, evidence, and reporting without itself being a benchmark.
_Avoid_: membench2, MemBench

**Coding Agent Memory Continuity Benchmark**:
The named benchmark for comparing complete external-memory mechanisms by how reliably and
efficiently they help coding agents complete ordered coding work.
_Avoid_: AgentMemBench, CodeMemoryBench

**BenchmarkSuite**:
An immutable, versioned manifest of RepositoryScenario identities and content hashes with one
scoring and protocol definition. Schema-1 ordered-progress suites own an AttemptPolicy and
PhaseDeadlinePolicy; a schema-2 learning suite owns a LearningEvaluationPolicy and
PhaseDeadlinePolicy. `core-v1` is the frozen historical four-task suite; `long-v1` is a separate
45-task ordered-progress suite. `learning-v1` is a separate evaluation-driven learning protocol;
none of them rewrites another suite's outcomes or scores.
_Avoid_: Dataset folder, case list, suite run

**LearningBenchmarkSuite**:
A strict schema-2 BenchmarkSuite whose scoring question is failure-to-memory-to-later-use rather
than ordered fail-fast completion. It binds the canonical diagnostic, structured-feedback,
exact-reuse, capture, ordinary-Unsolved continuation, timing, and scoring rules.
_Avoid_: A `long-v1` policy override, exposing hidden tests, retrying a historical score

**ContextPressureDiagnostic**:
A separately namespaced long-context stress measurement whose manifest must declare
`included_in_memory_score: false`. LongCodeBench belongs here and is never aggregated into a
Coding Agent Memory Continuity Benchmark score.
_Avoid_: LongCodeBench memory score, extra RepositoryScenario

**EvaluatorCatalog**:
An immutable suite-specific mapping from exact `(RepositoryScenario, repository revision)`
identities to digest-pinned evaluator images and bounded resource profiles. `long-v1` has 12
routes covering all 45 revisions; a missing, overlapping, or unadmitted route fails before formal
execution. Production artifact creation also binds the exact catalog/build-lock bytes and the
resolved evaluator dependency versions. It does not replace the suite, plan, or evaluator
implementation.
_Avoid_: Image tag map, dependency guess, core-v1 evaluator replacement

**RepositoryScenario**:
One repository evolution scenario containing a source revision, ordered CodingTasks, hash-pinned
public/private authoritative evaluation assets, reusable facts, reference solutions, and code-state
policy.
_Avoid_: BenchmarkCase, World, repo

**ExperimentPlan**:
An immutable declaration that pins one BenchmarkSuite, an optional scenario subset from that
suite, the Variants, repetition counts, and scheduling policy to run. It resolves the suite-owned
canonical execution policies; any explicit override makes the plan non-canonical and
non-comparative.
_Avoid_: Experiment config, run config

**AttemptPolicy**:
The BenchmarkSuite-owned canonical limits applied uniformly to CodingTask Attempts. It bounds retry
count and Agent-phase duration without acting as a cross-task scoring budget. Canonical suite
loading rejects Agent-phase durations above the production gateway's 7,200-second limit before
formal artifact creation.
_Avoid_: Run budget, cost score, provider timeout

**PhaseDeadlinePolicy**:
The BenchmarkSuite-owned canonical safety ceilings for memory setup, individual evaluation
invocations, the whole evaluation phase plus its setup/teardown overhead margin, Agent-phase close
barrier, finalization, memory cleanup, and environment close. Agent work and its close barrier use
independent clocks. It
requires typed candidate, mechanism, or infrastructure attribution rather than acting as a scoring
budget.
_Avoid_: Attempt timeout, provider timeout, one global timeout

**LearningEvaluationPolicy**:
The suite-owned policy for `learning-v1`: at most three medium-effort diagnostic Attempts with a
1,200-second absolute and 600-second trusted-no-progress deadline, an exact unchanged-candidate
cutoff of two, then one low-effort 90-second capture-only phase. Ordinary `Unsolved` continues to
the next CodingTask. It is not an ExperimentPlan override of the ordered-progress AttemptPolicy.
_Avoid_: Five-attempt fail-fast, one global effort tier, capture as another Attempt

**EvaluationInvocationPlan**:
The validator-compiled, deterministic list of authoritative evaluation invocations, required
partitions, ordering or concurrency groups, and worst-case deadline bound for one snapshot.
_Avoid_: Ad hoc pytest command, evaluator-selected test list, unbounded suite run

**Variant**:
One immutable experimental condition. Within a head-to-head mechanism comparison, peer Variants
differ only by MemoryMechanism.
_Avoid_: Arm, treatment

**BenchmarkRun**:
One independent execution of one Variant against one RepositoryScenario for one repetition, with
isolated workspace, memory, feedback, credentials, and run records.
_Avoid_: Trial, arm run, suite run

**FormalBenchmarkExecution**:
The separately authorized stage that executes the exact bytes of one production-bound experiment
manifest. Its manifest records the provider-lane identities, lane-local FIFO order, and concurrency
limits.
_Avoid_: Implicit batch continuation, an authorization inherited from planning or tests

**FormalExecutionLane**:
One manifest-bound, provider-isolated FIFO of BenchmarkRuns for exactly one CodingAgent/provider
identity. A formal comparison may run one Claude lane and one Codex lane concurrently, with at most
one active BenchmarkRun in each lane and two active BenchmarkRuns in total. OAuth lease, gateway,
container, workspace, recorder, and candidate-evidence state are never shared across lanes.
_Avoid_: Worker pool, provider concurrency greater than one, an unrecorded implementation detail

**CodingTask**:
One ordered coding problem inside a RepositoryScenario.
_Avoid_: Task, Step

**CodingTaskSession**:
The continuous CodingAgent session owned by one CodingTask; it persists across that CodingTask's
Attempts and is destroyed before the next CodingTask begins.
_Avoid_: TaskAgentSession, BenchmarkRun session, shared agent session, per-attempt session

**Attempt**:
One complete agent-phase, private-evaluation, and optional-public-feedback cycle for a CodingTask.
Only its bounded agent phase runs through the CodingTaskSession; later Attempts continue that same
session under the same AttemptPolicy.
_Avoid_: Independent agent invocation, new session, retry process

**LearningDiagnosticAttempt**:
One asynchronously supervised diagnostic Agent phase, frozen candidate, authoritative evaluation
or exact sealed reuse, and optional StructuredDiagnosticFeedback within a `learning-v1`
CodingTask. Its handle may publish candidate completion only after the evaluator snapshot is
frozen and that invocation's candidate-write grant is revoked. At most three share the current
CodingTaskSession; the next CodingTask still receives a fresh session.
_Avoid_: A blocking provider call owned by the scheduler thread, hidden-test disclosure,
capture-only phase, fresh evaluator on an unchanged candidate

**LearningDiagnosticSupervisor**:
The harness-owned monotonic-clock supervisor for one asynchronous LearningDiagnosticAttempt. It
alone timestamps candidate completion and trusted progress, enforces the 600-second no-progress
and 1,200-second absolute deadlines, rejects completion at or after either deadline, and then
attempts `revoke -> stop -> reap -> drain` exactly once. The manifest-bound
`equal-four-step-bounded-v1` policy divides the Agent-phase-close budget equally among those four
ordered operations and anchors a shared aggregate start/deadline before revoke. Each wait is
bounded by both its quarter-share and the remaining aggregate budget, and those aggregate
timestamps are sealed so inter-step gaps cannot evade the total deadline. A fully proven stop is
the scoreless `DIAGNOSTIC_LIVENESS_STOPPED` partial;
any unproven operation is the distinct scoreless `DIAGNOSTIC_STOP_BLOCKED` partial.
_Avoid_: Adapter-reported timing, stdout/heartbeat progress, accepting a late candidate,
infrastructure failure for an unproven diagnostic stop

**CodingAgent**:
The problem-solving role filled by Claude Code or Codex during formal benchmark execution.
_Avoid_: Model, runner

**ProjectOAuthEnrollment**:
The explicit operator command that may perform one official provider login outside a BenchmarkRun
and persist a reusable project-owned macOS Keychain item only after disposable credential-container
destruction and bootstrap close are proven. An existing `READY` item is reused without UI. Codex
keeps provider RPC and raw streams inside the disposable container; its dedicated fixed enrollment
envelope registers canonical `loginId` and `userCode` together before presenting the user code.
Container removal and bootstrap close share one absolute cleanup deadline, and a failed close is
not retried.
_Avoid_: Per-CodingTask login, implicit enrollment, ambient host credential import

**ProjectOAuthCodingTaskCredentials**:
The READY-only lease that materializes the enrolled source into one CodingTask's private Linux
tmpfs credential store, commits initial and per-Attempt rotation writebacks, and returns the source
to `READY` only after store destruction is proven. It exposes no login, browser handoff, or device
authorization capability. Claude's reusable materialization subprocess keeps ordinary CLI config
under `/home/agent/.claude` while the only secure-storage target remains
`/credential-store/.claude/.credentials.json`; Codex keeps its independent `.codex` store.
Claude initial-generation failures may attach the separately pinned, failure-only
materialization diagnostic only after the OAuth bootstrap grant has entered revocation,
all provider processes are quiescent, and the grant is closed. That diagnostic contains
only a closed phase, bounded request counts, and fixed credential-state booleans; it never
contains token/scope values, provider output, or raw exceptions.
_Avoid_: ProjectOAuthEnrollment, shared credential mount, interactive task authentication

**ReferenceSolutionAgent**:
A diagnostic CodingAgent that applies a known-correct solution to validate a RepositoryScenario
and the harness; it is excluded from formal agent and memory comparisons.
_Avoid_: GoldAgent, oracle agent

**MemoryMechanism**:
The complete external-memory experimental condition under one Variant, including capture,
storage, retrieval, read/write policy, and maintenance. Null and diagnostic conditions may use
the same contract but are excluded from production-mechanism ranking.
_Avoid_: Memory mode, memory environment

**MemoryIntegrationPoint**:
A declared surface through which a MemoryMechanism is installed before a CodingTask begins.
_Avoid_: Runtime callback, checkpoint, layer

**MemoryContribution**:
One provider-neutral element that a MemoryMechanism requests to install at a
MemoryIntegrationPoint.
_Avoid_: Element, hook config, memory effect

**MemorySetupPlan**:
An immutable declaration of a MemoryMechanism's contributions, state ownership, capability
requirements, and audit policy for one CodingTask within a BenchmarkRun.
_Avoid_: Memory event handlers, runtime setup, callback plan

**AppliedMemorySetupRecord**:
The immutable terminal form of an AppliedMemorySetupJournal, including complete or partial paths,
managed blocks, mounts, processes, hashes, owners, typed cleanup descriptors, and setup status. It
is the sole input used to remove task-scoped surfaces without calling the
MemoryMechanism again.
_Avoid_: Mutable setup state, uninstall callback, mechanism cleanup hook

**AppliedMemorySetupJournal**:
The append-only transactional journal opened before the first setup side effect. It seals each
prepared/applied contribution and cleanup descriptor so a partial setup can be rolled back in
reverse order and finalized as an AppliedMemorySetupRecord.
_Avoid_: Best-effort cleanup list, record created only after setup succeeds

**MemoryCleanupRecord**:
The immutable result of bounded reverse-order rollback or normal task-surface reconciliation from
an AppliedMemorySetupRecord: `cleaned`, `rolled_back`, or `cleanup_failed`, with typed attribution.
_Avoid_: Mutating AppliedMemorySetupRecord, best-effort teardown log

**MemoryState**:
The mutable state owned by one MemoryMechanism within one BenchmarkRun; it may persist across
CodingTasks but never across BenchmarkRuns or RepositoryScenarios.
_Avoid_: Workspace state, shared memory volume

**MemoryUsageEvidence**:
Harness-observed evidence that an installed memory surface was read, written, queried, or injected.
It is diagnostic evidence, not a mechanism-quality score or a universal `memory call` count.
_Avoid_: Memory call count, proof of usefulness

**LearningCapturePhase**:
The single low-effort, 90-second phase after a `learning-v1` position's final failed diagnostic.
It receives only structured behavior feedback, may write the declared durable MemoryState, must
run under a manifest-bound read-only candidate-workspace lease activated before Agent start, and
seals the exact lease/enforcement identity, zero candidate write attempts, lease close, and
grant/process/stream evidence. Before/after candidate-tree equality cannot excuse a transient write
and restore. It is not an Attempt and does not invoke the evaluator.
_Avoid_: Candidate repair, fourth Attempt, raw hidden-test writeback

**LearningCaptureReadOnlyWorkspaceLease**:
The harness-issued, manifest-bound capability contract for capture-only. It names the exact
capture, CodingTaskSession, candidate tree, revoked candidate-write grant, and read-only workspace
enforcement evidence before the Agent starts; completion proves the capability remained absent and
the lease closed. A final tree hash alone is not this proof.
_Avoid_: Agent promise not to write, before/after equality, writable workspace with rollback

**LearningSignalTrace**:
Typed evidence connecting one captured failure signal at position N to observable recall and
application at position N+1. N+1 must use a fresh CodingTaskSession and provider-session generation,
and its session-start MemoryState must equal N's close-sealed terminal durable hash even when
capture made no change or N was solved. When capture exists, the terminal hash must equal its
memory-after hash. Finished and partial reducers reconstruct the ordered prior, memory-written capture-id
registry; same-position, future, foreign, and unchanged-memory references are invalid, and capture,
read-only lease, and enforcement identities are globally unique. Seal/status validation repeats
that reconstruction. `observed`, `not_observed`, and `unknown` remain distinct. This supports
protocol attribution but does not by itself prove that memory caused a later pass.
_Avoid_: Reusing chat history, inferred causality, treating missing observation as no recall

**LearningPositionCloseEvidence**:
The terminal-memory and lifecycle proof for one learning position. Normal Agent close requires
completed close, candidate-write-grant revocation, process stop, process reap, and stream drain;
measured timing alone is insufficient. Deadline close reuses the exact four-step lifecycle and its
five matching facts. `agent_phase_close_safe` is distinct from `remaining_close_safe`, and both are
required for continuation. All close timing, credential-destruction, and isolation identities are
globally unique across completed and active positions, and seal/status validation rebuilds that
registry. Before encoding, the artifact boundary recursively revalidates the whole typed evidence
graph, including nested candidate, evaluation/reuse, feedback, timing, capture, close, and partial
active evidence. An exact incomplete lifecycle with safe downstream close remains
`DIAGNOSTIC_STOP_BLOCKED`; missing or unsafe downstream close is `POSITION_CLOSE_UNPROVEN`.
_Avoid_: Aggregate duration as closure proof, inferred terminal memory, infrastructure failure

**AgentInstructions**:
Provider-neutral standing instructions rendered into the project instruction source understood by
the selected CodingAgent.
_Avoid_: CLAUDE.md section, AGENTS.md prompt, prompt pointer

**MemoryAudit**:
The experiment-level post-execution typed verdict on whether memory behavior stayed within declared
state and information access rules after all BenchmarkRuns are sealed, including attribution,
disposition, and the earliest affected CodingTask position when a violation is localizable.
_Avoid_: Runtime guard, feedback sanitizer, memory evaluation

**PrivateEvaluationResult**:
The evaluator's confidential correctness result, including the typed EvaluationSnapshot and any
hidden-test information used to decide task correctness.
_Avoid_: Test output, feedback

**EvaluationSnapshot**:
A harness-produced, immutable set of stable per-test observations for one frozen candidate-code
state. It keeps visible and hidden test partitions separate and records tests that were not run as
unobserved rather than passed.
_Avoid_: Agent-reported pytest output, feedback, final test result

**AttemptCandidateEvidence**:
Recorder-owned, Agent-inaccessible evidence sealed for one frozen Attempt snapshot before private
evaluation and mutable runtime cleanup. It binds the task-entry source snapshot, the Attempt delta from the preceding evaluated
state, the cumulative task delta, their artifact SHA-256/size/changed paths, the repository source
revision, and the exact evaluator product-source tree hash. Deterministic `.git` control data is
the only excluded path. Formal evidence is retained indefinitely; diagnostic evidence has a
90-day minimum retention gate and cannot be pruned without a separately encrypted archive. Pending
secret-registry generations are merged by byte length before content traversal so scan cost does
not grow once per historical registration batch; exact-byte rejection and generation rechecks
remain unchanged.
_Avoid_: Agent patch, public diff, Git working tree, cleanup log

**EvaluationReuseEvidence**:
Hash-only proof that a learning diagnostic did not rerun the evaluator because its candidate tree,
lineage, evaluator runtime/configuration/invocation plan, and authoritative guard commitment exactly
matched the immediately preceding completed, scorable evaluation. It binds the source evidence and
records `evaluator_not_invoked=true`; it cannot reuse infrastructure-failed or drifted semantics.
_Avoid_: Similar patch, cached guess, carrying a pass across evaluator drift

**EvaluationSemanticCommitment**:
The harness-compiled commitment over the actual typed evaluator request: evaluator
id/runtime/configuration, canonical invocation plan and target/regression routing, required
partitions, every authoritative guard's safe execution/scoring descriptor, and a request-context
digest covering phase, candidate Python path, repository source, policy-resolution identity, and
the complete resolved policies. Public evidence retains only canonical digests, not private
evaluator content. Candidate, manifest expectation, and evaluator result must match the compiled
value; callers cannot supply an independent opaque hash.
_Avoid_: Self-reported semantics, guard aggregate detached from guard descriptors, request drift

**LearningTimingEvidence**:
The closed timing union `MeasuredTiming | ReusedTiming | NotRunTiming`. A measured operation binds
start/end/duration in one monotonic clock domain; reuse names its exact source evidence; an
intentionally absent operation records a fixed reason without inventing a zero duration.
Diagnostic Agent timing and trusted-progress timestamps are replaced with supervisor-owned
monotonic observations before candidate validation; provider- or adapter-supplied timing cannot
extend a deadline. When a diagnostic deadline already completed the manifest-bound four-step
Agent close, the later session-close record uses `ReusedTiming` bound to that exact lifecycle
evidence id and must copy its exact five Agent-close facts; it cannot execute or budget a second
Agent close. Candidate completion and public sealing share one progress replay rule: exact `1..N`
sequence, nondecreasing timestamps no later than completion, and strict admission before each
current absolute/inactivity deadline.
_Avoid_: Free-form elapsed text, zero for not run, duration detached from evidence identity

**CandidateEvidenceReplay**:
An offline reconstruction that first verifies the run summary commitment and exact
`records.jsonl` source seal, then verifies every referenced candidate artifact (including the
preceding Attempt), rebuilds the evaluator product-source tree, and confirms its tree hash. The
recorded private test observations and correctness verdict, when evaluation completed, are
authenticated by the same records commitment; replay does not silently re-run hidden tests.
_Avoid_: Re-running an Agent, trusting an unsealed patch, public hidden-test report

**ForensicRerun**:
A post-hoc, separately identified, non-comparative execution used to reacquire immutable evidence
for a historical question. It preserves the original suite and policies but does not replace or
amend historical scores. Provider-backed execution still requires a new exact-manifest
authorization, and a successful or failed rerun is evidence about the new execution rather than a
retroactive reconstruction of missing history.
_Avoid_: Formal repetition, replacement run, D79 repair, historical replay

**AuthoritativeGuardAsset**:
A hash-pinned, harness-owned visible or hidden test asset used for correctness or regression
evidence. Evaluation combines it with candidate product source; a writable candidate copy is never
the authoritative assertion source.
_Avoid_: Any repository test file, Agent-written test, candidate-controlled test source

**GuardAssetDivergence**:
Evidence that an Agent-visible candidate copy of an authoritative guard no longer matches its
manifest hash. A pre-run pristine mismatch is BenchmarkInvalid; a post-start divergence is a Scored
ProtocolFailed outcome. Actor is derived from clean hashes, ownership, and
observer evidence and may be candidate, mechanism, or unknown; it is never inferred from phase
alone. Neither can create PASS, recovery, or regression-free evidence.
_Avoid_: Test failure, BehaviorRegression, harmless patch

**CodingTaskOutcome**:
The terminal per-position result `Completed`, `Exhausted(max_attempts)`, `MechanismFailed(phase)`,
`ProtocolFailed(actor, reason)`, or `NotReached`. The separate `first_green_attempt: int | None`
preserves when candidate code first passed even if finalization or cleanup later failed. Ordered
terminal failure events are retained; terminal precedence is ProtocolFailed, MechanismFailed, Exhausted,
Completed, with the earliest sealed event as the tie-break within one class. Lifecycle code appends
events and calls one reducer; it never overwrites a prior outcome directly.
_Avoid_: GreenOutcome, AttemptsToGreen integer for every task, pass boolean

**CodingTaskPositionJournal**:
The append-only raw record opened by an atomic `PositionReached(k)` marker immediately before the
PreSetupEvaluation phase. `NotReached` means that marker never existed. The journal seals after the
raw outcome or RunAbort plus cleanup/close evidence. A later finding becomes a BenchmarkRunIncident;
before the next position is reached it may also seal a run-level `FailedBetweenPositions`, otherwise
audit derives an effective outcome. Neither path reopens raw position history.
_Avoid_: Attempt journal, mutable task result, inferring reached from an Attempt

**TerminalCodingTaskFailureEvent**:
One append-only, ordered `Exhausted`, `MechanismFailed`, or `ProtocolFailed` event that blocks the
current CodingTask from completing. Ordinary failed Attempts, candidate test timeouts, and
BehaviorRegressions remain in their own records and do not enter this terminal journal. All terminal
events remain even though a deterministic reducer derives one CodingTaskOutcome.
_Avoid_: Every failed Attempt, BehaviorRegression, overwriting the previous terminal failure

**EffectiveCodingTaskOutcome**:
The protocol-qualified outcome derived by metrics after MemoryAudit. An attributable audit
violation turns its earliest affected task into ProtocolFailed and later positions into NotReached;
an unlocalizable run-wide violation conservatively starts at position one. Raw outcomes remain
append-only diagnostics.
_Avoid_: Mutating raw CodingTaskOutcome, counting unaudited passes

**BenchmarkRunOutcome**:
The raw execution-seal result for a Scored run: `Completed`,
`FailedAt(task_position, CodingTaskOutcome)`, or `FailedBetweenPositions(after, before, incident_id)`
when an attributable protocol failure is discovered after one position seals and before the next is
reached. The boundary variant preserves both adjacent raw position outcomes and maps through its
incident's earliest affected position. It remains append-only after audit.
_Avoid_: BenchmarkRunDisposition, completion boolean, invalid status

**EffectiveBenchmarkRunOutcome**:
The protocol-qualified result derived after MemoryAudit: `Completed` or
`FailedAt(task_position, EffectiveCodingTaskOutcome)`. An audit violation maps to its earliest
affected position, or conservatively position one when it cannot be localized.
_Avoid_: Mutating BenchmarkRunOutcome, top-level post-audit ProtocolFailed run variant

**BenchmarkRunDisposition**:
Whether a run is `Scored`, `InfrastructureInvalid`, `BenchmarkInvalid`, or
`ExperimentContaminated`. Candidate/mechanism failures remain Scored ITT failures; only the other
three dispositions are excluded from effect estimation under a predeclared replacement policy.
_Avoid_: Valid boolean, one generic invalid status, excluding mechanism failures

**ExperimentContaminated**:
The block-level excluded disposition used when cross-Run or cross-Variant isolation can no longer be
proven. Scope starts at the earliest affected block, otherwise after the last verified clean
boundary, otherwise at the first block of the formal plan. Replacement is whole-block,
structure-equivalent, deterministically seeded, interleaved, retained alongside originals, and
bounded by pre-approved allowance.
_Avoid_: Dropping one bad-looking Run, ad hoc rerun, deleting contaminated evidence

**RunAbort**:
The phase, optional target task position, optional reached task position, partial state, and
evidence-integrity verdict sealed when an excluded run stops before an honest terminal
BenchmarkRunOutcome exists. A workspace-transition failure can target position k before it is
reached; a reached unresolved task is never mislabeled NotReached.
_Avoid_: CodingTaskOutcome for infrastructure failure, empty run result

**LearningTaskVerdict**:
The per-position learning result `Solved` or ordinary `Unsolved`. `Unsolved` requires the final
structured feedback, capture evidence, and continuation-safe close, then allows the ordered
sequence to continue. It is not legacy `Exhausted`, `FailedAt`, or an invalid disposition.
_Avoid_: Stopping the sequence after an ordinary miss, hiding capture failure as Unsolved

**LearningSequencePartial**:
A typed, scoreless learning result produced by invalid lineage/reuse/capture evidence,
infrastructure failure, a diagnostic liveness stop, blocked diagnostic cleanup, or unproven
Agent close, finalization, cleanup, credential destruction, environment close, or isolation.
An exact incomplete diagnostic lifecycle with matching close facts and safe remaining surfaces
retains `DIAGNOSTIC_STOP_BLOCKED`; missing or unsafe downstream close is
`POSITION_CLOSE_UNPROVEN`. Diagnostic stop
evidence binds the exact Attempt, task position, Agent session, provider-session generation, and
session-start memory state. It always fixes `formal_score_allowed=false`; partial status is useful,
but a complete formal score is forbidden.
_Avoid_: Scoring the completed prefix, converting missing positions to Unsolved

**LearningSequenceFinished**:
A protocol-complete learning run whose declared positions all have continuation-safe evidence. It
may feed a clearly labeled non-formal `LearningExperimentReport` containing grouped
LearningMethodPerformance values. In the current credential-free contract it still fixes
`formal_score_allowed=false`; protocol completeness does not substitute for admitted production
runtime evidence or fresh exact authorization.
_Avoid_: Calling credential-free aggregation a formal score, requiring every position to be Solved

**LearningExecutionStatus**:
The canonical, exact-manifest-bound public status for an evaluation-driven learning execution.
`LearningExecutionCompleted` commits to every manifest run and its consecutive position evidence
and fixes `protocol_complete=true`; because production admission is false, MemoryAudit, formal
summary, formal-score permission, and formal-score generation all remain false. The separate
non-formal `LearningExperimentReport` may summarize that complete evidence. Status construction
replays manifest-owned diagnostic, evaluation, capture, stop, and close policies against the
recursively validated evidence before emitting commitments; runner-time validation alone is not
trusted at this artifact boundary.
`LearningExecutionPartial` commits to completed runs, zero or more current partial runs and their
active positions, the exact remaining NotStarted run/position partition, and one allowlisted reason; it fixes
`protocol_complete=false` and the same four formal-stage flags false. The wire surface contains
only stable ids, ordinals, counts, and artifact SHA-256/byte-count seals.
_Avoid_: Scoring a prefix, free-form failure text, raw evaluator/provider data, a suffix not proven
against the exact manifest

**LearningRuntimeBinding**:
The exact diagnostic-then-capture runtime profiles for one CodingAgent/provider, including
requested/resolved model ids, phase-specific effort and deadlines, invocation-profile commitment,
and fresh live-evidence commitment. Existing single-profile production evidence cannot authorize
`learning-v1`; all declared CodingAgents need new phase-specific evidence and exact authorization.
The current credential-free manifest fixes production admission false even when all profile hashes
are declared.
_Avoid_: Reusing the fixed-high Codex profile, assuming Claude/Codex effort equivalence

**LearningProtocolManifest**:
The canonical credential-free learning contract binding exact suite bytes, every ordered run and
position, evaluator semantics, learning/timing/reuse policy, phase runtime declarations, and the
FormalExecutionLaneProtocol. It also binds `equal-four-step-bounded-v1`, which divides the declared
Agent-phase-close budget equally across diagnostic `revoke`, `stop`, `reap`, and `drain`. Its lanes
exactly partition runs, preserve provider-local FIFO, and bind lane identity plus total/per-lane
concurrency; this version has no production diagnostic adapter and always denies production
admission. Evaluator, capture, and whole-session close remain synchronous seams, so the local
supervisor contract is not an end-to-end live bounded-execution claim.
_Avoid_: Run ids outside the lane partition, implicit worker scheduling, an execution authorization

**LearningMethodPerformance**:
Manifest-grouped diagnostic, solve/repair, capture/write, N+1 recall/application, and typed-duration
aggregates for one CodingAgent × Variant × MemoryMechanism. A complete credential-free execution
may render these in a `LearningExperimentReport` with `protocol_complete=true` and
`formal_score_allowed=false`; formal scoring additionally requires an admitted exact production
manifest and fresh authorization.
_Avoid_: Leaderboard score from local protocol fixtures, ranking a partial execution

**ExperimentPaused**:
The neutral experiment-level status sealed after a `FailedAt` requests a global pause and every
active lane has reached a safe lifecycle seam. It binds the triggering run/outcome, all completed
run ids and record commitments, trigger-time closing runs, neutral partial runs, and the exact
lane-local NotStarted suffix. It is partial progress and can never claim MemoryAudit, a complete
summary, or a formal score.
_Avoid_: InfrastructureInvalid for a requested pause, BenchmarkInvalid, ExperimentContaminated,
marking remaining runs failed

**ExperimentPauseBlocked**:
The typed, scoreless experiment-level status used when the requested pause seals a neutral partial
record graph but cleanup or lane isolation is not proven, or when the completed triggering
`FailedAt` run itself lacks sufficient isolation evidence. It is also used when the bounded pause
drain expires: the host force-stops and reaps the isolated worker process group, preserves an exact
opaque record-prefix observation up to the fixed 64 MiB protocol ceiling when available, and
explicitly leaves lifecycle seam, credential,
environment, and isolation proof false. It retains completed, closing, safe paused,
blocked-partial, timed-out, and NotStarted partitions, fixes `resume_permitted=false`, and creates
no `ResumeAuthorizationRequest`. It is not a BenchmarkRun failure disposition.
_Avoid_: Authorizing resume from unproven isolation, RunAbort for a neutral pause, silently dropping
the blocked prefix, generating a formal score

**WorkerExitedUnsealedRunEvidence**:
A reaped active lane worker that produced no accepted BenchmarkRun terminal or neutral-pause
terminal while another recoverable `FailedAt` requested the experiment pause. Ready workers are
recovered as one two-phase batch, bounded by the same 64 MiB raw-record ceiling, so manifest order
cannot let this worker mask the `FailedAt`. Evidence records the truthful bounded exit code and an
opaque interrupted-record observation while fixing lifecycle seam, credential destruction,
environment close, isolation, resume, RunAbort, and failure-disposition claims to false. It makes
the experiment `PAUSE_BLOCKED`. Without a recoverable `FailedAt`, the original worker/recovery
error remains authoritative and this pause evidence is not created.
Every reaped worker is first recovered through a pinned artifact-root/no-follow records path,
including a worker whose `BaseProcess.start()` raised after fork. A durable `Completed`,
`FailedAt`, `RunAbort`, or neutral pause therefore keeps its real meaning; this evidence is legal
only after that recovery finds no accepted terminal.

**FormalLaneStartReservation**:
The short, process-shared linearization point ordering pause publication against a BenchmarkRun or
Attempt lifecycle start. Its lock protects only the reservation decision and is released before
`BaseProcess.start()` or Agent/container I/O, so a dead worker cannot strand pause publication.
The same gate exposes a one-shot wait notification beside worker sentinels, so publication wakes
the parent to establish the bounded drain deadline instead of leaving it in an unbounded wait or
misreporting the wake as a timeout.
Only a failure proven to precede invocation of `BaseProcess.start()` can release the claim and
remain NotStarted while a concurrent durable `FailedAt` is recovered. At or after that invocation,
process creation is uncertain and the run cannot be NotStarted. With a separate recoverable
`FailedAt`, a conclusively reaped partial start is first recovered from durable records and becomes
non-resumable `WorkerExitedUnsealedRunEvidence` in `PAUSE_BLOCKED` only when no accepted terminal
exists; without that trigger the original launch error remains authoritative. The pool retains and
boundedly stop/reaps the process group even if
its first cleanup fails, and no pause status may claim reap when final cleanup remains unproven.
_Avoid_: Holding a cross-process lock across lifecycle I/O, treating a partial fork as NotStarted,
masking unproven cleanup with ExperimentPaused

**ResumeAuthorizationRequest**:
The canonical request for a fresh exact authorization to resume an `ExperimentPaused` execution.
It binds the original manifest bytes, paused-status bytes, completed and neutral-partial record
commitments plus their canonical `records.jsonl` paths, and remaining lane suffix. Status carries
only an allowlisted `FailedAt` projection; arbitrary `ProtocolFailed.reason` text remains solely
behind the committed run-record source and is never copied into status or resume bytes.
Terminal-sealed completed BenchmarkRuns are never rerun.
A neutral partial BenchmarkRun is retained as its old epoch and, after complete cleanup, restarts
from its initial state in a new epoch; candidate patches and provider sessions are not carried over.
Every earlier manifest or dispatched resume authorization is recorded as consumed. Runtime
preflight is reversible: a failure before dispatch leaves the current request unconsumed, while a
successful preflight is revalidated and then durably consumes the request immediately before the
first lane can dispatch.
Control artifacts are read from a pinned artifact-root descriptor through a no-follow ancestor
chain; the entire path identity is revalidated after preflight. Each final epoch filename is
published only by an atomic no-replace rename of a fully written and fsynced private staging file,
so a crash cannot expose truncated status bytes as the public commit marker. Control-directory
creation uses the same pinned root and fsyncs every bound parent link even when retry observes a
pre-existing directory; one-shot authorization consumption applies the same rule before publishing
its marker.
Completed `RunAbort` prefixes are restored only after re-proving an unreached first-position
abort, absence of any `PositionReached`, emergency cleanup and batch-continuation safety, and the
exact incident kind/actor/integrity-to-disposition mapping. Live records and paused/blocked run-tree
moves use the same rooted, owner-controlled no-follow authority; each required ancestor link is
fsynced after binding before epoch publication by atomic no-replace directory rename.
_Avoid_: Reusing an exact-manifest authorization, continuing a provider session, restoring a
candidate patch, treating a neutral partial run as NotStarted

**AgentPhaseCloseFailureReason**:
An allowlisted, provider-data-free reason retained only when the Agent close barrier diagnoses a
terminal `usage_sealed` rejection. It may identify the safe close predicate that failed, but never
stores a raw exception, provider response, stream content, credential, or candidate evidence.
_Avoid_: Free-form error text, raw gateway output, inferring a reason not returned by the bound sidecar

**BenchmarkRunIncident**:
One append-only lifecycle or audit incident. A later infrastructure teardown incident does not erase
an already sealed Scored failure unless it proves that failure's evidence is itself unverifiable.
_Avoid_: Last error wins, mutating prior incident attribution

**BehaviorRegression**:
A stable visible or hidden regression-guard test changing from PASS in one comparable
EvaluationSnapshot to a non-infrastructure non-pass attributable to setup or candidate state in the
next. Visible and hidden sources
are reported separately. Pre-setup to post-setup transitions are SetupRegression; post-setup and
later adjacent Attempt transitions are NewAttemptRegression. Any-source aggregates are boolean
rates, not sums of visible and hidden test counts.
_Avoid_: Any edited file, protected-file violation, hidden-test failure only

**SetupRegression**:
A task-local BehaviorRegression from PreSetupEvaluation to TaskEntryEvaluation. It never opens an
OpenRegressionEpisode; removing the setup surface is neither recovery nor an episode-close reason.
A later CodingTask may produce a new independent SetupRegression.
_Avoid_: Setup episode, cross-task setup regression ledger, task_surface_removed closure

**OpenRegressionEpisode**:
A source-separated run-level record of a candidate-caused NewAttemptRegression that has not
recovered. Under a continue code-state policy it may remain open across CodingTasks; recovery, guard
retirement, and a reset boundary close it with different reasons. An unobserved guard remains open
with unknown recovery status.
_Avoid_: One task's adjacent transition, persistent failure count without history

**PublicFeedback**:
The explicitly sanitized projection of a PrivateEvaluationResult that may be shown to a later
Attempt or consumed by a pre-installed memory integration allowed by the protocol.
_Avoid_: Raw test result, private feedback

**StructuredDiagnosticFeedback**:
The `learning-v1` behavior-only PublicFeedback projection. It reports ordered `target` and
`regression` partitions as `pass` or `fail` with fixed action hints, while excluding hidden test
ids/names, selectors, paths, assertions, source, output, traces, evaluator internals, provider
payloads, credentials, and candidate patches. Infrastructure failure cannot be projected through
this type.
_Avoid_: No failure visibility, raw hidden-test details, free-form evaluator explanation
